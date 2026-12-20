package realtime

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"sync"
	"time"

	"github.com/google/uuid"
	"github.com/gorilla/websocket"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type Authenticator interface {
	Authenticate(context.Context, string, bool) (auth.Principal, error)
}

type Hub struct {
	auth     Authenticator
	repo     Repository
	log      *slog.Logger
	mu       sync.RWMutex
	peers    map[*peer]struct{}
	upgrader websocket.Upgrader
}

type peer struct {
	conn              *websocket.Conn
	token             string
	companyID, userID uuid.UUID
	send              chan []byte
	done              chan struct{}
	once              sync.Once
}

func NewHub(authenticator Authenticator, repo Repository, log *slog.Logger) (*Hub, error) {
	if authenticator == nil || repo == nil {
		return nil, errors.New("realtime: authentication and repository are required")
	}
	if log == nil {
		log = slog.Default()
	}
	return &Hub{auth: authenticator, repo: repo, log: log.With("layer", "transport", "component", "websocket"),
		peers: make(map[*peer]struct{}), upgrader: websocket.Upgrader{HandshakeTimeout: 5 * time.Second, ReadBufferSize: 1024, WriteBufferSize: 4096}}, nil
}

func (h *Hub) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	token := r.URL.Query().Get("token")
	if token == "" {
		if header := r.Header.Get("Authorization"); len(header) > 7 && header[:7] == "Bearer " {
			token = header[7:]
		}
	}
	if len(token) < 20 || len(token) > 4096 {
		httpjson.Error(w, http.StatusUnauthorized, "UNAUTHORIZED", "Unauthorized", requestctx.RequestID(r.Context()), nil)
		return
	}
	p, err := h.auth.Authenticate(r.Context(), "Bearer "+token, true)
	if err != nil {
		httpjson.Error(w, http.StatusUnauthorized, "UNAUTHORIZED", "Unauthorized", requestctx.RequestID(r.Context()), nil)
		return
	}
	if p.User.IsBlocked || (p.User.CompanyID == nil && p.User.Role != auth.RoleUnassignedOperator) ||
		(p.User.CompanyID != nil && p.User.Role == auth.RoleUnassignedOperator) ||
		(r.URL.Query().Has("companyId") && (p.User.CompanyID == nil || r.URL.Query().Get("companyId") != p.User.CompanyID.String())) {
		httpjson.Error(w, http.StatusForbidden, "ACCESS_DENIED", "Access denied", requestctx.RequestID(r.Context()), nil)
		return
	}
	conn, err := h.upgrader.Upgrade(w, r, nil)
	if err != nil {
		h.log.Warn("websocket upgrade failed", "request_id", requestctx.RequestID(r.Context()), "error", err)
		return
	}
	companyID := uuid.Nil
	if p.User.CompanyID != nil {
		companyID = *p.User.CompanyID
	}
	client := &peer{conn: conn, token: token, companyID: companyID, userID: p.User.ID,
		send: make(chan []byte, 64), done: make(chan struct{})}
	h.mu.Lock()
	h.peers[client] = struct{}{}
	h.mu.Unlock()
	h.log.Info("websocket connected", "request_id", requestctx.RequestID(r.Context()), "user_id", p.User.ID, "company_id", client.companyID)
	go h.writeLoop(client)
	h.readLoop(client)
	h.remove(client)
}

func (h *Hub) remove(client *peer) {
	client.close()
	h.mu.Lock()
	delete(h.peers, client)
	h.mu.Unlock()
	_ = client.conn.Close()
}

func (client *peer) close() { client.once.Do(func() { close(client.done) }) }

func (h *Hub) readLoop(client *peer) {
	client.conn.SetReadLimit(1024)
	_ = client.conn.SetReadDeadline(time.Now().Add(70 * time.Second))
	client.conn.SetPongHandler(func(string) error { return client.conn.SetReadDeadline(time.Now().Add(70 * time.Second)) })
	for {
		if _, _, err := client.conn.ReadMessage(); err != nil {
			return
		}
	}
}

func (h *Hub) writeLoop(client *peer) {
	ticker := time.NewTicker(30 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-client.done:
			return
		case body := <-client.send:
			_ = client.conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
			if err := client.conn.WriteMessage(websocket.TextMessage, body); err != nil {
				client.close()
				_ = client.conn.Close()
				return
			}
		case <-ticker.C:
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			p, err := h.auth.Authenticate(ctx, "Bearer "+client.token, false)
			cancel()
			if err != nil || !samePrincipal(p, client) {
				client.close()
				_ = client.conn.Close()
				return
			}
			_ = client.conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
			if err = client.conn.WriteMessage(websocket.PingMessage, nil); err != nil {
				client.close()
				_ = client.conn.Close()
				return
			}
		}
	}
}

func samePrincipal(p auth.Principal, client *peer) bool {
	if p.User.ID != client.userID || p.User.IsBlocked {
		return false
	}
	if client.companyID == uuid.Nil {
		return p.User.CompanyID == nil && p.User.Role == auth.RoleUnassignedOperator
	}
	return p.User.CompanyID != nil && *p.User.CompanyID == client.companyID && p.User.Role != auth.RoleUnassignedOperator
}

func (h *Hub) Publish(ctx context.Context, n Notification) error {
	if n.CompanyID == uuid.Nil || n.Type == "" {
		return ErrInvalidEvent
	}
	var ticket Ticket
	if n.TicketID != uuid.Nil {
		var err error
		ticket, err = h.repo.Ticket(ctx, n.CompanyID, n.TicketID)
		if err != nil {
			return err
		}
	}
	body, err := json.Marshal(map[string]any{"type": n.Type, "payload": n.Payload})
	if err != nil {
		return err
	}
	h.mu.RLock()
	clients := make([]*peer, 0, len(h.peers))
	for client := range h.peers {
		if client.companyID == n.CompanyID || n.Audience == "personal" && n.UserID != nil && client.userID == *n.UserID {
			clients = append(clients, client)
		}
	}
	h.mu.RUnlock()
	for _, client := range clients {
		p, authErr := h.auth.Authenticate(ctx, "Bearer "+client.token, false)
		if authErr != nil || !samePrincipal(p, client) {
			client.close()
			_ = client.conn.Close()
			continue
		}
		if !authorized(p, n, ticket) {
			continue
		}
		select {
		case <-client.done:
		case client.send <- body:
		default:
			client.close()
			_ = client.conn.Close()
		}
	}
	return nil
}

func authorized(p auth.Principal, n Notification, ticket Ticket) bool {
	if p.User.IsBlocked {
		return false
	}
	switch n.Audience {
	case "dispatch.operator_changed", "dispatch.mode_changed", "dispatch.queue_changed":
		if p.User.CompanyID == nil || *p.User.CompanyID != n.CompanyID {
			return false
		}
		if p.User.Role == auth.RoleAdmin {
			return true
		}
		if p.User.Role != auth.RoleOperatorL1 && p.User.Role != auth.RoleOperatorL2 {
			return false
		}
		return n.Audience == "dispatch.mode_changed" || n.Audience == "dispatch.operator_changed" && n.UserID != nil && *n.UserID == p.User.ID || n.Audience == "dispatch.queue_changed" && string(p.User.Role) == "operator_"+n.Line
	}
	if n.UserID != nil && *n.UserID != p.User.ID {
		return false
	}
	if n.Audience == "personal" {
		return n.UserID != nil
	}
	if p.User.CompanyID == nil || p.User.Role == auth.RoleUnassignedOperator {
		return false
	}
	if ticket.CompanyID != *p.User.CompanyID {
		return false
	}
	if p.User.Role == auth.RoleAdmin {
		return true
	}
	line := ""
	if p.User.Role == auth.RoleOperatorL1 {
		line = "l1"
	}
	if p.User.Role == auth.RoleOperatorL2 {
		line = "l2"
	}
	if line == "" {
		return false
	}
	owned := ticket.AssignedOperatorID != nil && *ticket.AssignedOperatorID == p.User.ID && ticket.Level == line
	switch n.Audience {
	case "queue", "status":
		return line == n.Line || line == n.PreviousLine
	case "message":
		return owned
	case "sla":
		return owned || ticket.AssignedOperatorID == nil && line == ticket.Level
	default:
		return false
	}
}

func (h *Hub) Close() {
	h.mu.Lock()
	clients := make([]*peer, 0, len(h.peers))
	for client := range h.peers {
		clients = append(clients, client)
	}
	h.mu.Unlock()
	for _, client := range clients {
		client.close()
		_ = client.conn.Close()
	}
}
