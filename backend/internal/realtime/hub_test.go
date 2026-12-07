package realtime

import (
	"context"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/gorilla/websocket"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

type authStub struct {
	mu        sync.Mutex
	principal auth.Principal
	revoked   bool
}

func (a *authStub) Authenticate(context.Context, string, bool) (auth.Principal, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.revoked {
		return auth.Principal{}, auth.ErrUnauthorized
	}
	return a.principal, nil
}
func (a *authStub) Revoke() { a.mu.Lock(); a.revoked = true; a.mu.Unlock() }

func waitForPeer(t *testing.T, hub *Hub, userID uuid.UUID) {
	t.Helper()
	deadline := time.NewTimer(5 * time.Second)
	defer deadline.Stop()
	ticker := time.NewTicker(5 * time.Millisecond)
	defer ticker.Stop()
	for {
		hub.mu.RLock()
		found := false
		for client := range hub.peers {
			if client.userID == userID {
				found = true
				break
			}
		}
		hub.mu.RUnlock()
		if found {
			return
		}
		select {
		case <-deadline.C:
			t.Fatal("WebSocket peer was not registered")
		case <-ticker.C:
		}
	}
}

func TestHubAuthenticatesAndRevokesWebSocket(t *testing.T) {
	companyID, ticketID, userID := uuid.New(), uuid.New(), uuid.New()
	a := &authStub{principal: auth.Principal{User: auth.User{ID: userID, CompanyID: &companyID, Role: auth.RoleOperatorL1}}}
	r := &repositoryStub{ticket: Ticket{ID: ticketID, CompanyID: companyID, Level: "l1", AssignedOperatorID: &userID}}
	hub, err := NewHub(a, r, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer hub.Close()
	server := httptest.NewServer(hub)
	defer server.Close()
	wsURL := "ws" + strings.TrimPrefix(server.URL, "http")
	_, response, err := websocket.DefaultDialer.Dial(wsURL, nil)
	if err == nil || response == nil || response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("missing token: %v %v", response, err)
	}
	if err := response.Body.Close(); err != nil {
		t.Fatal(err)
	}
	token := strings.Repeat("t", 40)
	_, response, err = websocket.DefaultDialer.Dial(wsURL+"?token="+token+"&companyId="+uuid.NewString(), nil)
	if err == nil || response == nil || response.StatusCode != http.StatusForbidden {
		t.Fatalf("wrong company: %v %v", response, err)
	}
	if err := response.Body.Close(); err != nil {
		t.Fatal(err)
	}
	conn, _, err := websocket.DefaultDialer.Dial(wsURL+"?token="+token+"&companyId="+companyID.String(), nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	waitForPeer(t, hub, userID)
	if err = hub.Publish(context.Background(), Notification{Type: "chat.message_received", CompanyID: companyID,
		TicketID: ticketID, Audience: "message", Payload: map[string]any{"ticketId": ticketID}}); err != nil {
		t.Fatal(err)
	}
	_ = conn.SetReadDeadline(time.Now().Add(5 * time.Second))
	_, body, err := conn.ReadMessage()
	if err != nil || !strings.Contains(string(body), "chat.message_received") {
		t.Fatalf("message: %s %v", body, err)
	}
	a.Revoke()
	if err = hub.Publish(context.Background(), Notification{Type: "chat.message_received", CompanyID: companyID,
		TicketID: ticketID, Audience: "message", Payload: map[string]any{"ticketId": ticketID}}); err != nil {
		t.Fatal(err)
	}
	_, _, err = conn.ReadMessage()
	if err == nil {
		t.Fatal("revoked session kept receiving")
	}
	var netErr net.Error
	if errors.As(err, &netErr) && netErr.Timeout() {
		t.Fatal("revoked session stayed open until read timeout")
	}
}

func TestNotificationAudienceUsesCurrentAssignmentAndLine(t *testing.T) {
	companyID, ticketID, ownerID := uuid.New(), uuid.New(), uuid.New()
	company := &companyID
	owner := auth.Principal{User: auth.User{ID: ownerID, CompanyID: company, Role: auth.RoleOperatorL1}}
	other := auth.Principal{User: auth.User{ID: uuid.New(), CompanyID: company, Role: auth.RoleOperatorL1}}
	l2 := auth.Principal{User: auth.User{ID: uuid.New(), CompanyID: company, Role: auth.RoleOperatorL2}}
	admin := auth.Principal{User: auth.User{ID: uuid.New(), CompanyID: company, Role: auth.RoleAdmin}}
	ticket := Ticket{ID: ticketID, CompanyID: companyID, Level: "l1", AssignedOperatorID: &ownerID}
	message := Notification{Audience: "message", Line: "l1"}
	if !authorized(owner, message, ticket) || authorized(other, message, ticket) || authorized(l2, message, ticket) || !authorized(admin, message, ticket) {
		t.Fatal("message audience leaked")
	}
	status := Notification{Audience: "status", Line: "l2", PreviousLine: "l1"}
	if !authorized(other, status, ticket) || !authorized(l2, status, ticket) {
		t.Fatal("status change did not reach both queues")
	}
	invited := Notification{Audience: "personal", UserID: &ownerID}
	if !authorized(owner, invited, ticket) || authorized(other, invited, ticket) {
		t.Fatal("invitation leaked")
	}
	unassigned := auth.Principal{User: auth.User{ID: ownerID, Role: auth.RoleUnassignedOperator}}
	if !authorized(unassigned, invited, Ticket{}) {
		t.Fatal("unassigned operator missed personal invitation")
	}
}

func TestUnassignedOperatorReceivesOnlyPersonalInvitation(t *testing.T) {
	companyID, userID := uuid.New(), uuid.New()
	a := &authStub{principal: auth.Principal{User: auth.User{ID: userID, Role: auth.RoleUnassignedOperator}}}
	r := &repositoryStub{}
	hub, err := NewHub(a, r, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer hub.Close()
	server := httptest.NewServer(hub)
	defer server.Close()
	conn, _, err := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(server.URL, "http")+"?token="+strings.Repeat("t", 40), nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	waitForPeer(t, hub, userID)
	if err = hub.Publish(context.Background(), Notification{Type: "operator.invited", CompanyID: companyID,
		Audience: "personal", UserID: &userID, Payload: map[string]any{"companyId": companyID, "operatorId": userID}}); err != nil {
		t.Fatal(err)
	}
	_ = conn.SetReadDeadline(time.Now().Add(5 * time.Second))
	_, body, err := conn.ReadMessage()
	if err != nil || !strings.Contains(string(body), "operator.invited") {
		t.Fatalf("invitation: %s %v", body, err)
	}
}
