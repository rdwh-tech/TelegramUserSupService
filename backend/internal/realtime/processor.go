package realtime

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/requestctx"
)

type Processor struct {
	repo      Repository
	hub       Broadcaster
	log       *slog.Logger
	mu        sync.Mutex
	processMu sync.Mutex
	seen      map[uuid.UUID]struct{}
	order     []uuid.UUID
}

func NewProcessor(repo Repository, hub Broadcaster, log *slog.Logger) (*Processor, error) {
	if repo == nil || hub == nil {
		return nil, errors.New("realtime: repository and broadcaster are required")
	}
	if log == nil {
		log = slog.Default()
	}
	return &Processor{repo: repo, hub: hub, log: log.With("layer", "service", "component", "realtime"), seen: make(map[uuid.UUID]struct{})}, nil
}

type envelope struct {
	EventID       uuid.UUID       `json:"event_id"`
	EventType     string          `json:"event_type"`
	SchemaVersion int             `json:"schema_version"`
	OccurredAt    time.Time       `json:"occurred_at"`
	CompanyID     uuid.UUID       `json:"company_id"`
	CorrelationID uuid.UUID       `json:"correlation_id"`
	Payload       json.RawMessage `json:"payload"`
}

type payload struct {
	Version            int64      `json:"version"`
	Level              string     `json:"level"`
	TicketID           uuid.UUID  `json:"ticket_id"`
	MessageID          uuid.UUID  `json:"message_id"`
	OperatorID         uuid.UUID  `json:"operator_id"`
	AssignedOperatorID *uuid.UUID `json:"assigned_operator_id"`
	EscalationLevel    string     `json:"escalation_level"`
	OldStatus          string     `json:"old_status"`
	NewStatus          string     `json:"new_status"`
	TriggerType        string     `json:"trigger_type"`
	SLAStatus          string     `json:"sla_status"`
	Metric             string     `json:"metric"`
	CalculatedAt       time.Time  `json:"calculated_at"`
	DeadlineAt         time.Time  `json:"deadline_at"`
	BreachedAt         time.Time  `json:"breached_at"`
	InvitedUserID      uuid.UUID  `json:"invited_user_id"`
}

func (p *Processor) Process(ctx context.Context, routing string, body []byte) error {
	p.processMu.Lock()
	defer p.processMu.Unlock()
	var event envelope
	if err := json.Unmarshal(body, &event); err != nil {
		return ErrInvalidEvent
	}
	if event.EventID == uuid.Nil || event.CompanyID == uuid.Nil || event.CorrelationID == uuid.Nil || event.SchemaVersion != 1 || event.OccurredAt.IsZero() || len(event.Payload) == 0 {
		return ErrInvalidEvent
	}
	if !validRouting(routing, event.EventType) {
		return ErrInvalidEvent
	}
	p.mu.Lock()
	_, duplicate := p.seen[event.EventID]
	p.mu.Unlock()
	if duplicate {
		return nil
	}
	var data payload
	if err := json.Unmarshal(event.Payload, &data); err != nil {
		return ErrInvalidEvent
	}
	ctx = requestctx.WithRequestID(ctx, event.CorrelationID.String(), true)
	notice, err := p.project(ctx, event, data)
	if err != nil {
		return err
	}
	if notice == nil {
		return nil
	}
	if err = p.hub.Publish(ctx, *notice); err != nil {
		return fmt.Errorf("realtime: publish notification: %w", err)
	}
	p.markSeen(event.EventID)
	p.log.Debug("realtime event processed", "request_id", event.CorrelationID, "event_id", event.EventID, "event_type", event.EventType)
	return nil
}

func validRouting(routing, kind string) bool {
	switch kind {
	case "sla.metrics_updated", "sla.breached":
		return routing == "api."+kind || routing == "realtime."+kind
	case "dispatch.operator_changed", "dispatch.queue_changed", "dispatch.mode_changed", "message.delivery_updated", "operator.invited":
		return routing == "realtime."+kind
	default:
		return routing == "analytics."+kind
	}
}

func (p *Processor) markSeen(id uuid.UUID) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if _, exists := p.seen[id]; exists {
		return
	}
	p.seen[id] = struct{}{}
	p.order = append(p.order, id)
	if len(p.order) > 10000 {
		delete(p.seen, p.order[0])
		p.order = p.order[1:]
	}
}

func (p *Processor) project(ctx context.Context, e envelope, data payload) (*Notification, error) {
	switch e.EventType {
	case "dispatch.operator_changed", "dispatch.mode_changed", "dispatch.queue_changed":
		n := &Notification{EventID: e.EventID, CompanyID: e.CompanyID, Type: e.EventType, Audience: e.EventType}
		switch e.EventType {
		case "dispatch.operator_changed":
			if data.OperatorID == uuid.Nil || data.Version < 1 {
				return nil, ErrInvalidEvent
			}
			n.UserID = &data.OperatorID
			n.Payload = map[string]any{"operatorId": data.OperatorID, "version": data.Version}
		case "dispatch.queue_changed":
			if data.TicketID == uuid.Nil || data.Level != "l1" && data.Level != "l2" {
				return nil, ErrInvalidEvent
			}
			n.Line = data.Level
			n.Payload = map[string]any{"ticketId": data.TicketID, "level": data.Level}
		default:
			if data.Version < 1 {
				return nil, ErrInvalidEvent
			}
			n.Payload = map[string]any{"version": data.Version}
		}
		return n, nil
	case "ticket.created", "ticket.assigned", "ticket.status_changed", "message.created", "message.delivery_updated", "sla.metrics_updated", "sla.breached":
		if data.TicketID == uuid.Nil && e.EventType != "message.delivery_updated" {
			return nil, ErrInvalidEvent
		}
	case "operator.invited":
		if data.InvitedUserID == uuid.Nil {
			return nil, ErrInvalidEvent
		}
		return &Notification{EventID: e.EventID, Type: "operator.invited", CompanyID: e.CompanyID, UserID: &data.InvitedUserID,
			Audience: "personal", Payload: map[string]any{"companyId": e.CompanyID, "operatorId": data.InvitedUserID}}, nil
	default:
		return nil, nil
	}
	var deliveryMessage Message
	if e.EventType == "message.delivery_updated" {
		if data.MessageID == uuid.Nil {
			return nil, ErrInvalidEvent
		}
		msg, err := p.repo.Message(ctx, e.CompanyID, data.MessageID)
		if err != nil {
			return nil, err
		}
		deliveryMessage = msg
		data.TicketID = msg.TicketID
	}
	ticket, err := p.repo.Ticket(ctx, e.CompanyID, data.TicketID)
	if err != nil {
		return nil, err
	}
	n := &Notification{EventID: e.EventID, CompanyID: e.CompanyID, TicketID: data.TicketID, Line: ticket.Level}
	switch e.EventType {
	case "ticket.created":
		if ticket.Status != "new" || ticket.Level != "l1" || ticket.AssignedOperatorID != nil {
			return nil, nil
		}
		n.Type, n.Audience = "ticket.created", "queue"
		n.Payload = map[string]any{"ticket": ticketDTO(ticket)}
	case "ticket.assigned":
		if data.OperatorID == uuid.Nil {
			return nil, ErrInvalidEvent
		}
		n.Type, n.Audience = "ticket.assigned", "queue"
		n.Payload = map[string]any{"ticketId": data.TicketID, "assignedTo": data.OperatorID}
	case "ticket.status_changed":
		if data.NewStatus == "" {
			return nil, ErrInvalidEvent
		}
		n.Type, n.Audience = "ticket.status_changed", "status"
		if data.TriggerType == "operator_escalate" {
			n.PreviousLine = "l1"
		}
		n.Payload = map[string]any{"ticketId": data.TicketID, "status": data.NewStatus, "previousStatus": data.OldStatus}
	case "message.created":
		if data.MessageID == uuid.Nil {
			return nil, ErrInvalidEvent
		}
		msg, loadErr := p.repo.Message(ctx, e.CompanyID, data.MessageID)
		if loadErr != nil {
			return nil, loadErr
		}
		if msg.TicketID != data.TicketID {
			return nil, ErrInvalidEvent
		}
		n.Type, n.Audience = "chat.message_received", "message"
		n.Payload = map[string]any{"ticketId": data.TicketID, "message": messageDTO(msg)}
	case "message.delivery_updated":
		n.Type, n.Audience = "chat.delivery_updated", "message"
		n.Payload = map[string]any{"ticketId": data.TicketID, "messageId": data.MessageID, "deliveryStatus": deliveryMessage.DeliveryStatus}
	case "sla.metrics_updated":
		if data.CalculatedAt.IsZero() || !validSLA(data.SLAStatus) {
			return nil, ErrInvalidEvent
		}
		if ticket.SLAStatus == nil {
			return nil, errors.New("realtime: SLA row not available")
		}
		n.Type, n.Audience = "sla.metrics_updated", "sla"
		n.Payload = map[string]any{"ticketId": data.TicketID, "slaStatus": ticket.SLAStatus, "calculatedAt": data.CalculatedAt}
	case "sla.breached":
		if (data.Metric != "frt" && data.Metric != "ttr") || data.DeadlineAt.IsZero() || data.BreachedAt.IsZero() || (data.EscalationLevel != "l1" && data.EscalationLevel != "l2") {
			return nil, ErrInvalidEvent
		}
		n.Type, n.Audience = "sla.breached", "sla"
		n.Payload = map[string]any{"ticketId": data.TicketID, "metric": data.Metric, "breachedAt": data.BreachedAt}
	}
	return n, nil
}

func validSLA(value string) bool {
	return value == "ok" || value == "warning" || value == "breached" || value == "paused"
}

func ticketDTO(t Ticket) map[string]any {
	name := ""
	if t.Client.FullName != nil {
		name = *t.Client.FullName
	}
	return map[string]any{"queuedAt": t.QueuedAt, "assignmentId": t.AssignmentID, "reserved": t.Reserved, "id": t.ID, "ticketNumber": t.Number, "companyId": t.CompanyID, "clientId": t.ClientID,
		"client": map[string]any{"id": t.Client.ID, "companyId": t.CompanyID, "telegramUserId": t.Client.TelegramUserID,
			"telegramChatId": t.Client.TelegramChatID, "username": t.Client.Username, "fullName": name, "createdAt": t.Client.CreatedAt},
		"assignedOperatorId": t.AssignedOperatorID, "status": t.Status, "escalationLevel": t.Level,
		"createdAt": t.CreatedAt, "updatedAt": t.UpdatedAt, "slaStatus": t.SLAStatus}
}

func messageDTO(m Message) map[string]any {
	text := ""
	if m.Content != nil {
		text = *m.Content
	}
	attachments := make([]map[string]any, 0, len(m.Attachments))
	for _, a := range m.Attachments {
		attachments = append(attachments, map[string]any{"id": a.ID, "messageId": m.ID,
			"fileType": a.FileType, "fileUrl": "/api/attachments/" + a.ID.String() + "/file", "fileName": a.FileName, "fileSizeBytes": a.FileSizeBytes})
	}
	return map[string]any{"id": m.ID, "ticketId": m.TicketID, "senderType": m.SenderType,
		"senderUserId": m.SenderUserID, "text": text, "entities": m.Entities, "attachments": attachments,
		"isDelivered": m.DeliveryStatus == "delivered", "createdAt": m.CreatedAt}
}
