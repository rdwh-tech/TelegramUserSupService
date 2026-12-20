// Package miniapp owns the client-only Telegram session and dialog API.
package miniapp

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/storage"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"gorm.io/gorm"
)

type Fault string

func (f Fault) Error() string { return string(f) }

const (
	Invalid       Fault = "VALIDATION_ERROR"
	Unauthorized  Fault = "UNAUTHORIZED"
	InvalidLaunch Fault = "INVALID_INIT_DATA"
	Replay        Fault = "INIT_DATA_REPLAYED"
	StartRequired Fault = "BOT_START_REQUIRED"
	Unavailable   Fault = "BOT_UNAVAILABLE"
	NotFound      Fault = "NOT_FOUND"
	Mismatch      Fault = "IDEMPOTENCY_MISMATCH"
	Stale         Fault = "STALE_CYCLE"
	Closed        Fault = "TICKET_CLOSED"
	AlreadyRated  Fault = "ALREADY_RATED"
	Active        Fault = "CLIENT_ACTIVE_TICKET_EXISTS"
	NoReopen      Fault = "REOPEN_NOT_ALLOWED"
)

type ClientPrincipal struct {
	CompanyID, ClientID uuid.UUID
	Session             [32]byte
}
type Session struct {
	AccessToken string    `json:"accessToken"`
	ExpiresAt   time.Time `json:"expiresAt"`
}
type Tokens interface {
	BotToken(context.Context, uuid.UUID) (string, error)
}
type Service struct {
	db     *gorm.DB
	files  *storage.Local
	tokens Tokens
	clock  func() time.Time
}

func New(db *gorm.DB, tokens Tokens) *Service {
	return &Service{db: db, tokens: tokens, clock: time.Now}
}

func verify(raw, token string, now time.Time) (int64, []byte, error) {
	values, err := url.ParseQuery(raw)
	if err != nil || len(raw) > 16384 || token == "" {
		return 0, nil, InvalidLaunch
	}
	var lines []string
	for k, list := range values {
		if len(list) != 1 || k == "" || strings.ContainsAny(k, "\r\n=") || strings.ContainsAny(list[0], "\r\n") {
			return 0, nil, InvalidLaunch
		}
		if k != "hash" {
			lines = append(lines, k+"="+list[0])
		}
	}
	sort.Strings(lines)
	signed, err := hex.DecodeString(values.Get("hash"))
	if err != nil || len(signed) != 32 {
		return 0, nil, InvalidLaunch
	}
	secret := hmac.New(sha256.New, []byte("WebAppData"))
	secret.Write([]byte(token))
	mac := hmac.New(sha256.New, secret.Sum(nil))
	mac.Write([]byte(strings.Join(lines, "\n")))
	if !hmac.Equal(signed, mac.Sum(nil)) {
		return 0, nil, InvalidLaunch
	}
	stamp, err := strconv.ParseInt(values.Get("auth_date"), 10, 64)
	if err != nil || stamp < now.Unix()-300 || stamp > now.Unix()+30 {
		return 0, nil, InvalidLaunch
	}
	var user struct {
		ID  int64 `json:"id"`
		Bot bool  `json:"is_bot"`
	}
	if json.Unmarshal([]byte(values.Get("user")), &user) != nil || user.ID <= 0 || user.Bot || values.Has("chat") {
		return 0, nil, InvalidLaunch
	}
	switch values.Get("chat_type") {
	case "", "sender", "private":
	default:
		return 0, nil, InvalidLaunch
	}
	fingerprint := sha256.Sum256(signed)
	return user.ID, fingerprint[:], nil
}
func (s *Service) Exchange(ctx context.Context, co uuid.UUID, raw string) (Session, error) {
	if co == uuid.Nil || raw == "" || len(raw) > 16384 {
		return Session{}, Invalid
	}
	bot, err := s.tokens.BotToken(ctx, co)
	if err != nil || bot == "" {
		return Session{}, Unavailable
	}
	now := s.clock().UTC().Truncate(time.Microsecond)
	id, launch, err := verify(raw, bot, now)
	if err != nil {
		return Session{}, err
	}
	sum := sha256.Sum256([]byte(bot))
	fingerprint := hex.EncodeToString(sum[:])
	// Count bindings with the same trusted cross-company access as the bot supervisor.
	var count int64
	if err = s.db.WithContext(ctx).Table("bot_configs").Where("bot_token_hash=? AND is_connected", fingerprint).Count(&count).Error; err != nil {
		return Session{}, err
	}
	if count != 1 {
		return Session{}, Unavailable
	}
	var secret [32]byte
	if _, err = rand.Read(secret[:]); err != nil {
		return Session{}, err
	}
	out := Session{"mini." + co.String() + "." + base64.RawURLEncoding.EncodeToString(secret[:]), now.Add(time.Hour)}
	hash := sha256.Sum256([]byte(out.AccessToken))
	err = database.WithinCompany(ctx, s.db, co, func(db *gorm.DB) error {
		var connected bool
		if err := db.Raw(`SELECT true FROM companies c JOIN bot_configs b ON c.id=b.company_id WHERE c.id=? AND c.is_active AND b.is_connected AND b.bot_token_hash=? FOR SHARE OF b,c`, co, fingerprint).Scan(&connected).Error; err != nil {
			return err
		}
		if !connected {
			return Unavailable
		}
		var client struct{ ID uuid.UUID }
		res := db.Raw("SELECT id FROM clients WHERE company_id=? AND telegram_user_id=? AND telegram_chat_id>0", co, id).Scan(&client)
		if res.Error != nil {
			return res.Error
		}
		if client.ID == uuid.Nil {
			return StartRequired
		}
		res = db.Exec(`INSERT INTO miniapp_sessions(token_hash,company_id,client_id,init_hash,bot_token_hash,created_at,expires_at)
 VALUES(decode(?,'hex'),?,?,decode(?,'hex'),?,?,?) ON CONFLICT(company_id,init_hash) DO NOTHING`, hex.EncodeToString(hash[:]), co, client.ID, hex.EncodeToString(launch), fingerprint, now, out.ExpiresAt)
		if res.Error != nil {
			return res.Error
		}
		if res.RowsAffected == 0 {
			return Replay
		}
		return nil
	})
	if err != nil {
		return Session{}, err
	}
	return out, nil
}
func (s *Service) Authenticate(ctx context.Context, bearer string) (ClientPrincipal, error) {
	var p ClientPrincipal
	parts := strings.Split(bearer, ".")
	if len(parts) != 3 || parts[0] != "Bearer mini" || len(parts[1]) != 36 || len(parts[2]) != 43 {
		return p, Unauthorized
	}
	co, err := uuid.Parse(parts[1])
	if err != nil || co == uuid.Nil {
		return p, Unauthorized
	}
	p.CompanyID = co
	p.Session = sha256.Sum256([]byte(strings.TrimPrefix(bearer, "Bearer ")))
	err = database.WithinCompany(ctx, s.db, co, func(db *gorm.DB) error {
		var row struct{ ClientID uuid.UUID }
		res := db.Raw(`SELECT s.client_id FROM miniapp_sessions s JOIN companies c ON c.id=s.company_id
 JOIN clients u ON u.id=s.client_id AND u.company_id=s.company_id
 JOIN bot_configs b ON b.company_id=s.company_id AND s.bot_token_hash=b.bot_token_hash
 WHERE s.company_id=? AND s.token_hash=? AND s.expires_at>? AND s.revoked_at IS NULL AND c.is_active AND b.is_connected AND u.telegram_chat_id>0`, co, p.Session[:], s.clock()).Scan(&row)
		if res.Error != nil {
			return res.Error
		}
		if row.ClientID == uuid.Nil {
			return Unauthorized
		}
		p.ClientID = row.ClientID
		return nil
	})
	return p, err
}

func (s *Service) Cleanup(ctx context.Context) error {
	var companies []struct{ ID uuid.UUID }
	if err := s.db.WithContext(ctx).Table("companies").Select("id").Scan(&companies).Error; err != nil {
		return err
	}
	for _, co := range companies {
		if err := database.WithinCompany(ctx, s.db, co.ID, func(db *gorm.DB) error {
			return db.Exec("DELETE FROM miniapp_sessions WHERE company_id=? AND expires_at<=?", co.ID, s.clock()).Error
		}); err != nil {
			return err
		}
	}
	if s.files != nil {
		return s.files.Reconcile(ctx, s.clock().Add(-24*time.Hour), func(id uuid.UUID) (bool, error) {
			var found bool
			err := s.db.WithContext(ctx).Raw("SELECT EXISTS(SELECT 1 FROM message_attachments WHERE id=?)", id).Scan(&found).Error
			return found, err
		})
	}
	return nil
}
