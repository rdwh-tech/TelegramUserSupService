//go:build integration

package app

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/config"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/models"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

func TestAPIJourneyKeepsCompaniesIsolated(t *testing.T) {
	dsn := appTestDSN(t)
	db, err := gorm.Open(postgres.Open(dsn), &gorm.Config{Logger: logger.Default.LogMode(logger.Silent)})
	if err != nil {
		t.Fatal(err)
	}
	if err := models.MigrateUp(db); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		sqlDB, dbErr := db.DB()
		if dbErr == nil {
			if closeErr := sqlDB.Close(); closeErr != nil {
				t.Errorf("close database: %v", closeErr)
			}
		}
	})

	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	if err := listener.Close(); err != nil {
		t.Fatal(err)
	}
	cfg := &config.Config{
		Db: config.DbConfig{Dsn: dsn, ConnectTimeout: time.Second, MaxOpenConns: 10,
			MaxIdleConns: 2, ConnMaxLifetime: time.Minute},
		Auth:                  config.AuthConfig{Secret: "integration-test-secret-for-api-journey"},
		AttachmentStoragePath: t.TempDir(),
		Server: config.HttpServerConfig{HTTPAddr: address, ReadHeaderTimeout: time.Second,
			IdleTimeout: time.Second, ShutdownTimeout: time.Second, ReadinessTimeout: time.Second},
	}
	ctx, cancel := context.WithCancel(context.Background())
	result := make(chan error, 1)
	go func() { result <- Run(ctx, cfg) }()
	t.Cleanup(func() {
		cancel()
		select {
		case runErr := <-result:
			if runErr != nil {
				t.Errorf("stop API: %v", runErr)
			}
		case <-time.After(3 * time.Second):
			t.Error("API did not stop")
		}
	})

	client := &http.Client{Timeout: 3 * time.Second}
	baseURL := "http://" + address
	deadline := time.Now().Add(5 * time.Second)
	for {
		response, requestErr := client.Get(baseURL + "/ready")
		if requestErr == nil {
			if closeErr := response.Body.Close(); closeErr != nil {
				t.Fatal(closeErr)
			}
			if response.StatusCode == http.StatusOK {
				break
			}
		}
		select {
		case runErr := <-result:
			t.Fatalf("API stopped before readiness: %v", runErr)
		default:
		}
		if time.Now().After(deadline) {
			t.Fatalf("API did not become ready: %v", requestErr)
		}
		time.Sleep(20 * time.Millisecond)
	}

	request := func(method, path, token, key string, payload any, want int) map[string]any {
		t.Helper()
		var body io.Reader
		if payload != nil {
			data, marshalErr := json.Marshal(payload)
			if marshalErr != nil {
				t.Fatal(marshalErr)
			}
			body = bytes.NewReader(data)
		}
		httpRequest, requestErr := http.NewRequestWithContext(context.Background(), method, baseURL+path, body)
		if requestErr != nil {
			t.Fatal(requestErr)
		}
		if token != "" {
			httpRequest.Header.Set("Authorization", "Bearer "+token)
		}
		if key != "" {
			httpRequest.Header.Set("Idempotency-Key", key)
		}
		if payload != nil {
			httpRequest.Header.Set("Content-Type", "application/json")
		}
		response, requestErr := client.Do(httpRequest)
		if requestErr != nil {
			t.Fatal(requestErr)
		}
		data, readErr := io.ReadAll(response.Body)
		if closeErr := response.Body.Close(); closeErr != nil {
			t.Fatal(closeErr)
		}
		if readErr != nil {
			t.Fatal(readErr)
		}
		if response.StatusCode != want {
			t.Fatalf("%s %s: status=%d, want=%d, body=%s", method, path, response.StatusCode, want, data)
		}
		if len(data) == 0 {
			return nil
		}
		var decoded map[string]any
		if err := json.Unmarshal(data, &decoded); err != nil {
			t.Fatal(err)
		}
		return decoded
	}

	register := func(login, company string) (string, uuid.UUID) {
		t.Helper()
		registered := request(http.MethodPost, "/api/auth/register", "", "", map[string]any{
			"login": login, "password": "valid-password-123", "fullName": "Test Admin", "role": "admin",
		}, http.StatusCreated)
		access, ok := registered["accessToken"].(string)
		if !ok || access == "" {
			t.Fatalf("missing access token: %+v", registered)
		}
		created := request(http.MethodPost, "/api/company", access, "", map[string]any{
			"name": company, "timezone": "UTC",
		}, http.StatusCreated)
		companyBody, ok := created["company"].(map[string]any)
		if !ok {
			t.Fatalf("missing company: %+v", created)
		}
		id, err := uuid.Parse(fmt.Sprint(companyBody["id"]))
		if err != nil {
			t.Fatal(err)
		}
		return access, id
	}
	accessA, companyA := register("journey-admin-a", "Journey A")
	accessB, companyB := register("journey-admin-b", "Journey B")
	var nonWorkingDays int64
	if err := db.Raw(`SELECT count(*) FROM company_schedules WHERE company_id = ? AND is_working_day = false`, companyA).
		Scan(&nonWorkingDays).Error; err != nil || nonWorkingDays != 2 {
		t.Fatalf("default non-working days=%d, err=%v", nonWorkingDays, err)
	}
	botA, botB := "journey-bot-token-company-a-1234567890", "journey-bot-token-company-b-1234567890"
	for companyID, token := range map[uuid.UUID]string{companyA: botA, companyB: botB} {
		hash := sha256.Sum256([]byte(token))
		if err := db.Exec(`INSERT INTO bot_service_tokens(company_id, token_hash) VALUES (?, ?)`,
			companyID, hex.EncodeToString(hash[:])).Error; err != nil {
			t.Fatal(err)
		}
	}

	ticketKey := uuid.NewString()
	ticketPayload := map[string]any{"telegram_user_id": 101, "telegram_chat_id": 202, "full_name": "Test Client"}
	ticket := request(http.MethodPost, "/internal/bot/v1/tickets", botA, ticketKey, ticketPayload, http.StatusCreated)
	replayedTicket := request(http.MethodPost, "/internal/bot/v1/tickets", botA, ticketKey, ticketPayload, http.StatusCreated)
	if ticket["ticket_id"] == nil || ticket["ticket_id"] != replayedTicket["ticket_id"] {
		t.Fatalf("ticket replay changed result: first=%+v replay=%+v", ticket, replayedTicket)
	}
	ticketID := fmt.Sprint(ticket["ticket_id"])
	request(http.MethodGet, "/api/tickets/"+ticketID, accessA, "", nil, http.StatusOK)
	request(http.MethodGet, "/api/tickets/"+ticketID, accessB, "", nil, http.StatusNotFound)
	request(http.MethodGet, "/api/tickets/"+ticketID+"/messages", accessB, "", nil, http.StatusNotFound)

	operator := request(http.MethodPost, "/api/auth/register", "", "", map[string]any{
		"login": "journey-operator", "password": "valid-password-123", "fullName": "Test Operator", "role": "operator",
	}, http.StatusCreated)
	operatorAccess := fmt.Sprint(operator["accessToken"])
	connectionCode := request(http.MethodGet, "/api/operator/connection-code", operatorAccess, "", nil, http.StatusOK)
	invitation := request(http.MethodPost, "/api/operator/invitations", accessA, "", map[string]any{
		"connectionCode": connectionCode["code"], "roleToAssign": "operator_l1",
	}, http.StatusCreated)
	request(http.MethodPost, "/api/operator/invitations/"+fmt.Sprint(invitation["id"])+"/accept", operatorAccess, "", nil, http.StatusOK)

	clientMessage := request(http.MethodPost, "/internal/bot/v1/tickets/"+ticketID+"/messages", botA, "", map[string]any{
		"type": "text", "content": "Need help", "telegram_message_id": 303,
	}, http.StatusCreated)
	duplicateMessage := request(http.MethodPost, "/internal/bot/v1/tickets/"+ticketID+"/messages", botA, "", map[string]any{
		"type": "text", "content": "Need help", "telegram_message_id": 303,
	}, http.StatusOK)
	if clientMessage["message_id"] != duplicateMessage["message_id"] {
		t.Fatalf("client message replay changed ID: first=%+v replay=%+v", clientMessage, duplicateMessage)
	}
	request(http.MethodPost, "/api/tickets/"+ticketID+"/assign", operatorAccess, "", nil, http.StatusOK)
	answer := request(http.MethodPost, "/api/tickets/"+ticketID+"/messages", operatorAccess, "", map[string]any{
		"text": "We can help",
	}, http.StatusCreated)
	answerID := fmt.Sprint(answer["id"])
	request(http.MethodPost, "/internal/bot/v1/messages/"+answerID+"/delivery", botA, "", map[string]any{
		"delivered": true,
	}, http.StatusNoContent)
	request(http.MethodPost, "/api/tickets/"+ticketID+"/close", operatorAccess, "", nil, http.StatusOK)
	request(http.MethodPost, "/internal/bot/v1/tickets/"+ticketID+"/rating", botA, "", map[string]any{
		"score": 5,
	}, http.StatusCreated)
	var ratedEvents int64
	if err := db.Raw(`SELECT count(*) FROM outbox_events WHERE event_type = 'ticket.rated' AND aggregate_id = ?`, ticketID).
		Scan(&ratedEvents).Error; err != nil || ratedEvents != 1 {
		t.Fatalf("ticket rating outbox events=%d, err=%v", ratedEvents, err)
	}

	broadcastKey := uuid.NewString()
	broadcastBody := map[string]any{"messageText": "Service update"}
	campaign := request(http.MethodPost, "/api/broadcasts", accessA, broadcastKey, broadcastBody, http.StatusCreated)
	replay := request(http.MethodPost, "/api/broadcasts", accessA, broadcastKey, broadcastBody, http.StatusOK)
	if campaign["id"] == nil || campaign["id"] != replay["id"] || campaign["totalRecipients"] != float64(1) {
		t.Fatalf("campaign snapshot or replay: first=%+v replay=%+v", campaign, replay)
	}
	campaignID := fmt.Sprint(campaign["id"])
	request(http.MethodGet, "/api/broadcasts/"+campaignID, accessB, "", nil, http.StatusNotFound)
	page := request(http.MethodGet, "/internal/bot/v1/broadcasts/"+campaignID+"/recipients", botA, "", nil, http.StatusOK)
	if recipients, ok := page["items"].([]any); !ok || len(recipients) != 1 {
		t.Fatalf("campaign recipients: %+v", page)
	}
	request(http.MethodGet, "/internal/bot/v1/broadcasts/"+campaignID+"/recipients", botB, "", nil, http.StatusNotFound)
	progress := map[string]any{"sent": 1, "failed": 0, "finished": true}
	request(http.MethodPost, "/internal/bot/v1/broadcasts/"+campaignID+"/progress", botA, "", progress, http.StatusNoContent)
	request(http.MethodPost, "/internal/bot/v1/broadcasts/"+campaignID+"/progress", botA, "", progress, http.StatusNoContent)
	completed := request(http.MethodGet, "/api/broadcasts/"+campaignID, accessA, "", nil, http.StatusOK)
	if completed["status"] != "completed" || completed["sentCount"] != float64(1) {
		t.Fatalf("campaign progress: %+v", completed)
	}
	var eventCount int64
	if err := db.Raw(`SELECT count(*) FROM outbox_events WHERE event_type = 'broadcast.requested' AND company_id = ?`, companyA).
		Scan(&eventCount).Error; err != nil || eventCount != 1 {
		t.Fatalf("broadcast outbox events=%d, err=%v", eventCount, err)
	}
}
