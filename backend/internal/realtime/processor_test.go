package realtime

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

type repositoryStub struct {
	ticket  Ticket
	message Message
	err     error
}

func (r *repositoryStub) Ticket(_ context.Context, companyID, ticketID uuid.UUID) (Ticket, error) {
	if r.err != nil {
		return Ticket{}, r.err
	}
	if r.ticket.CompanyID != companyID || r.ticket.ID != ticketID {
		return Ticket{}, ErrNotFound
	}
	return r.ticket, nil
}
func (r *repositoryStub) Message(_ context.Context, companyID, messageID uuid.UUID) (Message, error) {
	if r.err != nil {
		return Message{}, r.err
	}
	if r.ticket.CompanyID != companyID || r.message.ID != messageID {
		return Message{}, ErrNotFound
	}
	return r.message, nil
}

type broadcasterStub struct {
	notices []Notification
	err     error
}

func (b *broadcasterStub) Publish(_ context.Context, n Notification) error {
	b.notices = append(b.notices, n)
	return b.err
}

func eventBody(t *testing.T, companyID uuid.UUID, kind string, payload any) []byte {
	t.Helper()
	data, err := json.Marshal(map[string]any{"event_id": uuid.New(), "event_type": kind, "schema_version": 1,
		"occurred_at": time.Now().UTC(), "company_id": companyID, "correlation_id": uuid.New(), "payload": payload})
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestProcessorProjectsSLAAndDeduplicates(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	status := "warning"
	r := &repositoryStub{ticket: Ticket{ID: ticketID, CompanyID: companyID, Status: "new", Level: "l1", SLAStatus: &status}}
	b := &broadcasterStub{}
	p, err := NewProcessor(r, b, nil)
	if err != nil {
		t.Fatal(err)
	}
	body := eventBody(t, companyID, "sla.metrics_updated", map[string]any{"ticket_id": ticketID, "sla_status": "warning", "calculated_at": time.Now().UTC()})
	if err = p.Process(context.Background(), "api.sla.metrics_updated", body); err != nil {
		t.Fatal(err)
	}
	if err = p.Process(context.Background(), "api.sla.metrics_updated", body); err != nil {
		t.Fatal(err)
	}
	if len(b.notices) != 1 || b.notices[0].Type != "sla.metrics_updated" || b.notices[0].Audience != "sla" {
		t.Fatalf("notifications: %+v", b.notices)
	}
	breach := eventBody(t, companyID, "sla.breached", map[string]any{"ticket_id": ticketID, "metric": "frt", "deadline_at": time.Now().UTC(), "breached_at": time.Now().UTC(), "escalation_level": "l1"})
	if err = p.Process(context.Background(), "api.sla.breached", breach); err != nil {
		t.Fatal(err)
	}
	if len(b.notices) != 2 || b.notices[1].Type != "sla.breached" {
		t.Fatalf("breach notification: %+v", b.notices)
	}
}

func TestProcessorAcceptsSLAFanoutOnOtherInstance(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	status := "breached"
	repo := &repositoryStub{ticket: Ticket{ID: ticketID, CompanyID: companyID, Level: "l2", SLAStatus: &status}}
	firstHub, secondHub := &broadcasterStub{}, &broadcasterStub{}
	first, err := NewProcessor(repo, firstHub, nil)
	if err != nil {
		t.Fatal(err)
	}
	second, err := NewProcessor(repo, secondHub, nil)
	if err != nil {
		t.Fatal(err)
	}
	body := eventBody(t, companyID, "sla.metrics_updated", map[string]any{
		"ticket_id": ticketID, "sla_status": status, "calculated_at": time.Now().UTC(),
	})
	for _, route := range []string{"api.sla.metrics_updated", "realtime.sla.metrics_updated"} {
		if err := first.Process(context.Background(), route, body); err != nil {
			t.Fatal(err)
		}
	}
	if err := second.Process(context.Background(), "realtime.sla.metrics_updated", body); err != nil {
		t.Fatal(err)
	}
	if len(firstHub.notices) != 1 || len(secondHub.notices) != 1 {
		t.Fatalf("fanout notifications: first=%d second=%d", len(firstHub.notices), len(secondHub.notices))
	}
}

func TestProcessorRejectsInvalidEventsAndRetriesMissingMetric(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	r := &repositoryStub{ticket: Ticket{ID: ticketID, CompanyID: companyID, Status: "new", Level: "l1"}}
	b := &broadcasterStub{}
	p, _ := NewProcessor(r, b, nil)
	if err := p.Process(context.Background(), "api.sla.metrics_updated", []byte("not-json")); !errors.Is(err, ErrInvalidEvent) {
		t.Fatalf("malformed: %v", err)
	}
	body := eventBody(t, companyID, "sla.metrics_updated", map[string]any{"ticket_id": ticketID, "sla_status": "warning", "calculated_at": time.Now().UTC()})
	if err := p.Process(context.Background(), "api.sla.metrics_updated", body); err == nil || errors.Is(err, ErrInvalidEvent) {
		t.Fatalf("missing metric should retry: %v", err)
	}
	if err := p.Process(context.Background(), "analytics.sla.metrics_updated", body); !errors.Is(err, ErrInvalidEvent) {
		t.Fatalf("wrong route: %v", err)
	}
	if len(b.notices) != 0 {
		t.Fatal("invalid event was published")
	}
}

func TestProcessorProjectsMessagesAndSkipsStaleQueueCard(t *testing.T) {
	companyID, ticketID, messageID := uuid.New(), uuid.New(), uuid.New()
	content := "secret message"
	r := &repositoryStub{ticket: Ticket{ID: ticketID, CompanyID: companyID, Status: "in_progress", Level: "l1"},
		message: Message{ID: messageID, TicketID: ticketID, SenderType: "client", Content: &content, DeliveryStatus: "delivered"}}
	b := &broadcasterStub{}
	p, _ := NewProcessor(r, b, nil)
	created := eventBody(t, companyID, "ticket.created", map[string]any{"ticket_id": ticketID})
	if err := p.Process(context.Background(), "analytics.ticket.created", created); err != nil {
		t.Fatal(err)
	}
	if len(b.notices) != 0 {
		t.Fatal("stale ticket inserted into queue")
	}
	message := eventBody(t, companyID, "message.created", map[string]any{"ticket_id": ticketID, "message_id": messageID})
	if err := p.Process(context.Background(), "analytics.message.created", message); err != nil {
		t.Fatal(err)
	}
	if len(b.notices) != 1 || b.notices[0].Type != "chat.message_received" || b.notices[0].Audience != "message" {
		t.Fatalf("message notification: %+v", b.notices)
	}
}

func TestProcessorProjectsDeliveryStatusFromStoredMessage(t *testing.T) {
	companyID, ticketID, messageID := uuid.New(), uuid.New(), uuid.New()
	repo := &repositoryStub{ticket: Ticket{ID: ticketID, CompanyID: companyID, Level: "l1"},
		message: Message{ID: messageID, TicketID: ticketID, DeliveryStatus: "failed"}}
	hub := &broadcasterStub{}
	processor, err := NewProcessor(repo, hub, nil)
	if err != nil {
		t.Fatal(err)
	}
	body := eventBody(t, companyID, "message.delivery_updated", map[string]any{"message_id": messageID})
	if err := processor.Process(context.Background(), "realtime.message.delivery_updated", body); err != nil {
		t.Fatal(err)
	}
	if len(hub.notices) != 1 || hub.notices[0].Type != "chat.delivery_updated" {
		t.Fatalf("delivery notification: %+v", hub.notices)
	}
	got := hub.notices[0].Payload.(map[string]any)
	if got["deliveryStatus"] != "failed" || got["ticketId"] != ticketID {
		t.Fatalf("delivery payload: %+v", got)
	}
}

func TestProcessorRoutesInvitationOnlyToNamedUser(t *testing.T) {
	companyID, userID := uuid.New(), uuid.New()
	b := &broadcasterStub{}
	p, _ := NewProcessor(&repositoryStub{}, b, nil)
	body := eventBody(t, companyID, "operator.invited", map[string]any{"invited_user_id": userID})
	if err := p.Process(context.Background(), "realtime.operator.invited", body); err != nil {
		t.Fatal(err)
	}
	if len(b.notices) != 1 || b.notices[0].UserID == nil || *b.notices[0].UserID != userID || b.notices[0].Audience != "personal" {
		t.Fatalf("invitation: %+v", b.notices)
	}
}

func TestDispatchAudiences(t *testing.T) {
	co, id, other := uuid.New(), uuid.New(), uuid.New()
	b := &broadcasterStub{}
	p, _ := NewProcessor(&repositoryStub{err: errors.New("unexpected ticket read")}, b, nil)
	for i, kind := range []string{"dispatch.operator_changed", "dispatch.queue_changed", "dispatch.mode_changed"} {
		body := eventBody(t, co, kind, map[string]any{"operator_id": id, "level": "l1", "ticket_id": uuid.New(), "version": 2})
		if err := p.Process(context.Background(), "realtime."+kind, body); err != nil {
			t.Fatal(err)
		}
		n := b.notices[i]
		for _, tc := range []struct {
			id, company uuid.UUID
			role        auth.Role
			allow       bool
		}{
			{id, co, auth.RoleOperatorL1, true}, {uuid.New(), co, auth.RoleAdmin, true}, {uuid.New(), co, auth.RoleOperatorL1, i != 0}, {uuid.New(), co, auth.RoleOperatorL2, i == 2}, {id, other, auth.RoleAdmin, false},
		} {
			if authorized(auth.Principal{User: auth.User{ID: tc.id, CompanyID: &tc.company, Role: tc.role}}, n, Ticket{}) != tc.allow {
				t.Fatal(kind, tc)
			}
		}
	}
}
