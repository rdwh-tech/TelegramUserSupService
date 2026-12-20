package messages

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

type fakeRepository struct {
	ticket        Ticket
	items         []Message
	prior         *Message
	events        []Event
	rating        *Rating
	preview       string
	responses     int
	replies       int
	statusChanges int
	deliveries    int
	created       int
	delivery      Message
	emitErr       error
	attachments   []Attachment
	attachment    Attachment
}

func (r *fakeRepository) WithinCompany(_ context.Context, companyID uuid.UUID, fn func(Repository) error) error {
	if companyID != r.ticket.CompanyID {
		return ErrNotFound
	}
	return fn(r)
}
func (r *fakeRepository) Ticket(_ context.Context, companyID, ticketID uuid.UUID, _ bool) (Ticket, error) {
	if companyID != r.ticket.CompanyID || ticketID != r.ticket.ID {
		return Ticket{}, ErrNotFound
	}
	return r.ticket, nil
}
func (r *fakeRepository) List(context.Context, uuid.UUID, uuid.UUID) ([]Message, error) {
	return r.items, nil
}
func (r *fakeRepository) ByTelegramID(context.Context, uuid.UUID, int64) (*Message, error) {
	return r.prior, nil
}
func (r *fakeRepository) Create(_ context.Context, m Message) error {
	r.created++
	r.items = append(r.items, m)
	return nil
}
func (r *fakeRepository) CreateAttachments(_ context.Context, items []Attachment) error {
	r.attachments = append(r.attachments, items...)
	return nil
}
func (r *fakeRepository) Attachment(context.Context, uuid.UUID, uuid.UUID) (Attachment, Ticket, error) {
	if r.attachment.ID == uuid.Nil {
		return Attachment{}, Ticket{}, ErrNotFound
	}
	return r.attachment, r.ticket, nil
}

type fakeStore struct{ data map[uuid.UUID][]byte }

func (s *fakeStore) Put(_ context.Context, id uuid.UUID, data []byte) error {
	s.data[id] = data
	return nil
}
func (s *fakeStore) Open(_ context.Context, id uuid.UUID) (io.ReadCloser, error) {
	return io.NopCloser(bytes.NewReader(s.data[id])), nil
}
func (s *fakeStore) Remove(_ context.Context, id uuid.UUID) error { delete(s.data, id); return nil }

type fakeSource struct {
	data  []byte
	count int
}

func (s *fakeSource) Download(context.Context, uuid.UUID, string) ([]byte, error) {
	s.count++
	return s.data, nil
}
func (r *fakeRepository) UpdatePreview(_ context.Context, _ Ticket, value string, _ time.Time) error {
	r.preview = value
	return nil
}
func (r *fakeRepository) RecordClientReply(context.Context, Ticket, time.Time) error {
	r.replies++
	return nil
}
func (r *fakeRepository) RecordFirstResponse(context.Context, Ticket, time.Time) error {
	r.responses++
	return nil
}
func (r *fakeRepository) RecordStatus(context.Context, uuid.UUID, string, string, time.Time) error {
	r.statusChanges++
	return nil
}
func (r *fakeRepository) MessageForDelivery(context.Context, uuid.UUID, uuid.UUID) (Message, error) {
	return r.delivery, nil
}
func (r *fakeRepository) RecordDelivery(context.Context, uuid.UUID, string, *int64, *string, time.Time) error {
	r.deliveries++
	return nil
}
func (r *fakeRepository) CreateRating(_ context.Context, rating Rating, _ *string) error {
	if r.rating != nil {
		return ErrRatingExists
	}
	r.rating = &rating
	return nil
}
func (r *fakeRepository) Emit(_ context.Context, e Event) error {
	r.events = append(r.events, e)
	return r.emitErr
}

func fixture(t *testing.T) (*Service, *fakeRepository, auth.Principal) {
	t.Helper()
	companyID, ticketID, operatorID := uuid.New(), uuid.New(), uuid.New()
	r := &fakeRepository{ticket: Ticket{ID: ticketID, CompanyID: companyID, Number: 10, ChatID: 22,
		Status: "in_progress", Level: "l1", AssignedOperatorID: &operatorID, Cycle: 1}}
	s, err := NewService(r, nil)
	if err != nil {
		t.Fatal(err)
	}
	s.now = func() time.Time { return time.Date(2026, 12, 6, 8, 0, 0, 0, time.UTC) }
	p := auth.Principal{User: auth.User{ID: operatorID, CompanyID: &companyID, Role: auth.RoleOperatorL1}}
	return s, r, p
}

func TestListRequiresCurrentAssignmentOrAdmin(t *testing.T) {
	s, r, p := fixture(t)
	r.items = []Message{{ID: uuid.New(), TicketID: r.ticket.ID}}
	items, err := s.List(context.Background(), p, r.ticket.ID)
	if err != nil || len(items) != 1 {
		t.Fatalf("list: %v %v", items, err)
	}
	p.User.ID = uuid.New()
	if _, err = s.List(context.Background(), p, r.ticket.ID); !errors.Is(err, ErrForbidden) {
		t.Fatalf("other operator: %v", err)
	}
	p.User.Role = auth.RoleAdmin
	if _, err = s.List(context.Background(), p, r.ticket.ID); err != nil {
		t.Fatalf("admin: %v", err)
	}
	otherCompany := uuid.New()
	p.User.CompanyID = &otherCompany
	if _, err = s.List(context.Background(), p, r.ticket.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("other company: %v", err)
	}
}

func TestSendOperatorEmitsRecipientSpecificEvents(t *testing.T) {
	s, r, p := fixture(t)
	text := " Hello "
	msg, err := s.SendOperator(context.Background(), p, r.ticket.ID, &text)
	if err != nil {
		t.Fatal(err)
	}
	if msg.Content == nil || *msg.Content != "Hello" || r.responses != 1 || r.created != 1 || len(r.events) != 2 {
		t.Fatalf("message or events: %+v %+v", msg, r)
	}
	if r.events[0].RoutingKey != "analytics.message.created" || r.events[1].RoutingKey != "bot."+r.ticket.CompanyID.String()+".message.operator" {
		t.Fatalf("routing: %+v", r.events)
	}
	var analytics map[string]any
	if err = json.Unmarshal(r.events[0].Payload, &analytics); err != nil {
		t.Fatal(err)
	}
	if _, found := analytics["content"]; found {
		t.Fatal("analytics event contains message text")
	}
	if analytics["is_first_operator_response"] != true {
		t.Fatal("first response missing")
	}
	r.ticket.Status = "closed"
	if _, err = s.SendOperator(context.Background(), p, r.ticket.ID, &text); !errors.Is(err, ErrForbidden) {
		t.Fatalf("closed: %v", err)
	}
}

func TestCreateClientDuplicateAndWaitingTransition(t *testing.T) {
	s, r, _ := fixture(t)
	r.ticket.Status = "waiting_client"
	text := "Problem"
	in := ClientInput{Type: "text", Content: &text, TelegramMessageID: 42, Attachments: []ClientAttachment{}}
	result, err := s.CreateClient(context.Background(), r.ticket.CompanyID, r.ticket.ID, in)
	if err != nil {
		t.Fatal(err)
	}
	if result.Duplicate || result.TicketStatus != "in_progress" || r.preview != text || r.replies != 1 || r.statusChanges != 1 || len(r.events) != 2 {
		t.Fatalf("client result: %+v %+v", result, r)
	}
	r.prior = &r.items[0]
	r.ticket.Status = "closed"
	result, err = s.CreateClient(context.Background(), r.ticket.CompanyID, r.ticket.ID, in)
	if err != nil || !result.Duplicate || r.created != 1 {
		t.Fatalf("replay: %+v %v", result, err)
	}
	r.prior = nil
	if _, err = s.CreateClient(context.Background(), r.ticket.CompanyID, r.ticket.ID, in); !errors.Is(err, ErrClosed) {
		t.Fatalf("closed: %v", err)
	}
}

func TestRateAndDeliveryAreBoundToTicketAndIdempotent(t *testing.T) {
	s, r, _ := fixture(t)
	if _, err := s.Rate(context.Background(), r.ticket.CompanyID, r.ticket.ID, 5, nil); !errors.Is(err, ErrNotClosed) {
		t.Fatal(err)
	}
	r.ticket.Status = "closed"
	rating, err := s.Rate(context.Background(), r.ticket.CompanyID, r.ticket.ID, 5, nil)
	if err != nil || rating.Score != 5 || len(r.events) != 1 {
		t.Fatalf("rating: %+v %v", rating, err)
	}
	if _, err = s.Rate(context.Background(), r.ticket.CompanyID, r.ticket.ID, 5, nil); !errors.Is(err, ErrRatingExists) {
		t.Fatal(err)
	}
	r.delivery = Message{ID: uuid.New(), TicketID: r.ticket.ID, SenderType: "operator", DeliveryStatus: "pending"}
	if err = s.Delivery(context.Background(), r.ticket.CompanyID, r.delivery.ID, true, nil, nil); err != nil || r.deliveries != 1 {
		t.Fatalf("delivery: %v", err)
	}
	if len(r.events) != 2 || r.events[1].RoutingKey != "realtime.message.delivery_updated" {
		t.Fatalf("delivery event: %+v", r.events)
	}
	r.delivery.DeliveryStatus = "delivered"
	if err = s.Delivery(context.Background(), r.ticket.CompanyID, r.delivery.ID, true, nil, nil); err != nil || r.deliveries != 1 {
		t.Fatalf("duplicate delivery: %v", err)
	}
	if err = s.Delivery(context.Background(), r.ticket.CompanyID, r.delivery.ID, false, nil, nil); !errors.Is(err, ErrValidation) {
		t.Fatalf("invalid failure: %v", err)
	}
}

func TestOperatorFileOnlyDoesNotCompleteFirstResponse(t *testing.T) {
	s, r, p := fixture(t)
	store := &fakeStore{data: map[uuid.UUID][]byte{}}
	s.SetFileStore(store)
	pdf := []byte("%PDF-1.7\nbody")
	msg, err := s.SendOperatorWithFiles(context.Background(), p, r.ticket.ID, nil, []Upload{{FileName: "report.pdf", Data: pdf}}, "plain")
	if err != nil {
		t.Fatal(err)
	}
	if r.responses != 0 || len(msg.Attachments) != 1 || len(store.data) != 1 {
		t.Fatalf("file-only response: %+v", msg)
	}
	var payload map[string]any
	if err = json.Unmarshal(r.events[0].Payload, &payload); err != nil {
		t.Fatal(err)
	}
	if payload["has_text"] != false || payload["has_attachments"] != true || payload["is_first_operator_response"] != false {
		t.Fatalf("analytics payload: %+v", payload)
	}
	r.attachment = msg.Attachments[0]
	_, file, err := s.OpenWebAttachment(context.Background(), p, r.attachment.ID)
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		if err := file.Close(); err != nil {
			t.Errorf("close attachment: %v", err)
		}
	}()
	got, err := io.ReadAll(file)
	if err != nil || !bytes.Equal(got, pdf) {
		t.Fatalf("download: %q %v", got, err)
	}
	p.User.ID = uuid.New()
	if _, _, err = s.OpenWebAttachment(context.Background(), p, r.attachment.ID); !errors.Is(err, ErrForbidden) {
		t.Fatalf("unauthorized file: %v", err)
	}
}

func TestClientMediaAndDuplicateSkipDownload(t *testing.T) {
	s, r, _ := fixture(t)
	store := &fakeStore{data: map[uuid.UUID][]byte{}}
	source := &fakeSource{data: []byte("%PDF-1.7\nbody")}
	s.SetFileStore(store)
	s.SetClientFileSource(source)
	in := ClientInput{Type: "document", TelegramMessageID: 55, Attachments: []ClientAttachment{{FileType: "document", TelegramFileID: "tg-id", FileName: "report.pdf", MIMEType: "application/pdf", FileSizeBytes: int64(len(source.data))}}}
	result, err := s.CreateClient(context.Background(), r.ticket.CompanyID, r.ticket.ID, in)
	if err != nil || result.Duplicate || len(r.attachments) != 1 || r.attachments[0].TelegramFileID != "tg-id" || r.preview != "[document]" {
		t.Fatalf("client media: %+v %v", result, err)
	}
	r.prior = &r.items[0]
	result, err = s.CreateClient(context.Background(), r.ticket.CompanyID, r.ticket.ID, in)
	if err != nil || !result.Duplicate || source.count != 1 {
		t.Fatalf("duplicate media: %+v %v", result, err)
	}
	bad := in
	bad.Attachments = []ClientAttachment{{FileType: "document", TelegramFileID: "tg-id", FileName: "report.pdf", MIMEType: "application/pdf", FileSizeBytes: 1}}
	r.prior = nil
	if _, err = s.CreateClient(context.Background(), r.ticket.CompanyID, r.ticket.ID, bad); !errors.Is(err, ErrValidation) {
		t.Fatalf("bad size: %v", err)
	}
}

func TestClosedTicketReadScope(t *testing.T) {
	id, other := uuid.New(), uuid.New()
	p := auth.Principal{User: auth.User{ID: id, Role: auth.RoleOperatorL1}}
	ticket := Ticket{Status: "closed", Level: "l1", LastOperatorID: &id}
	if !canRead(p, ticket) {
		t.Fatal("operator cannot read own archive")
	}
	ticket.LastOperatorID = &other
	if canRead(p, ticket) {
		t.Fatal("L1 operator can read another operator's archive")
	}
	p.User.Role = auth.RoleOperatorL2
	if canRead(p, ticket) {
		t.Fatal("L2 operator can read L1 archive")
	}
	ticket.Level = "l2"
	if !canRead(p, ticket) {
		t.Fatal("L2 archive unavailable")
	}
	ticket.Status = "in_progress"
	if canRead(p, ticket) {
		t.Fatal("unassigned active conversation exposed")
	}
}

func TestFormattedEventIsolation(t *testing.T) {
	s, r, p := fixture(t)
	source := "** hello **"
	msg, e := s.SendOperatorWithFiles(context.Background(), p, r.ticket.ID, &source, nil, "md1")
	if e != nil || msg.Content == nil || *msg.Content != " hello " || len(r.events) != 2 {
		t.Fatal(msg, e)
	}
	var bot, analytics map[string]any
	if err := json.Unmarshal(r.events[0].Payload, &analytics); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(r.events[1].Payload, &bot); err != nil {
		t.Fatal(err)
	}
	if analytics["content"] != nil || analytics["entities"] != nil || analytics["has_text"] != true || bot["entities"] == nil || bot["content"] != " hello " {
		t.Fatal(bot, analytics)
	}
}
