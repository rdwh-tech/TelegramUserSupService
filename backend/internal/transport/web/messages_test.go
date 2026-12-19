package web_test

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/app"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	webtransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/web"
)

type webMessageStub struct {
	files  []messages.Upload
	format string
	text   *string
	items  []messages.Message
	err    error
}

func (s *webMessageStub) List(context.Context, auth.Principal, uuid.UUID) ([]messages.Message, error) {
	return s.items, s.err
}
func (s *webMessageStub) SendOperator(_ context.Context, _ auth.Principal, id uuid.UUID, text *string) (messages.Message, error) {
	s.text = text
	return messages.Message{ID: uuid.New(), TicketID: id, SenderType: "operator", Content: text, DeliveryStatus: "pending", CreatedAt: time.Now()}, s.err
}
func (s *webMessageStub) SendOperatorWithFiles(ctx context.Context, p auth.Principal, id uuid.UUID, text *string, files []messages.Upload, format string) (messages.Message, error) {
	s.format = format
	s.files = files
	return s.SendOperator(ctx, p, id, text)
}
func (s *webMessageStub) OpenWebAttachment(context.Context, auth.Principal, uuid.UUID) (messages.Attachment, io.ReadCloser, error) {
	return messages.Attachment{}, nil, messages.ErrNotFound
}

func TestWebMessageRoutesMapHistoryAndMultipartUpload(t *testing.T) {
	companyID, ticketID := uuid.New(), uuid.New()
	authService := &ticketAuthStub{principal: auth.Principal{User: auth.User{CompanyID: &companyID, Role: auth.RoleOperatorL1}}}
	service := &webMessageStub{items: []messages.Message{{ID: uuid.New(), TicketID: ticketID, SenderType: "client", DeliveryStatus: "delivered", CreatedAt: time.Now()}}}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	h := webtransport.NewHandler(authService, nil, nil, log)
	h.SetMessageService(service)
	router := app.NewRouterWithAuth(func(context.Context) error { return nil }, time.Second, log, h)
	request := httptest.NewRequest(http.MethodGet, "/api/tickets/"+ticketID.String()+"/messages", nil)
	response := httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"isDelivered":true`) {
		t.Fatalf("history: %d %s", response.Code, response.Body.String())
	}
	for _, tc := range []struct{ body, format string }{
		{`{"text":"**hello**"}`, ""}, {`{"text":"**hello**","format":"md1"}`, "md1"},
	} {
		request = httptest.NewRequest(http.MethodPost, "/api/tickets/"+ticketID.String()+"/messages", strings.NewReader(tc.body))
		request.Header.Set("Content-Type", "application/json")
		response = httptest.NewRecorder()
		router.ServeHTTP(response, request)
		if response.Code != http.StatusCreated || service.format != tc.format || service.text == nil || *service.text != "**hello**" {
			t.Fatal(tc, response.Code, service.format)
		}
	}
	service.format = ""
	var body bytes.Buffer
	form := multipart.NewWriter(&body)
	if err := form.WriteField("text", "caption"); err != nil {
		t.Fatal(err)
	}
	if err := form.WriteField("format", "md1"); err != nil {
		t.Fatal(err)
	}
	file, err := form.CreateFormFile("files", "report.pdf")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = file.Write([]byte("%PDF-1.7")); err != nil {
		t.Fatal(err)
	}
	if err = form.Close(); err != nil {
		t.Fatal(err)
	}
	request = httptest.NewRequest(http.MethodPost, "/api/tickets/"+ticketID.String()+"/messages", &body)
	request.Header.Set("Content-Type", form.FormDataContentType())
	response = httptest.NewRecorder()
	router.ServeHTTP(response, request)
	if response.Code != http.StatusCreated || service.format != "md1" || len(service.files) != 1 || service.files[0].FileName != "report.pdf" || service.text == nil || *service.text != "caption" {
		t.Fatalf("upload: %d %+v %s", response.Code, service.files, response.Body.String())
	}
}
