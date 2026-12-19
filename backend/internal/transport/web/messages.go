package web

import (
	"context"
	"errors"
	"io"
	"mime"
	"net/http"
	"strconv"
	"strings"

	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	"github.com/rdwh-tech/TelegramUserSupService/internal/transport/httpjson"
)

type MessageService interface {
	List(context.Context, auth.Principal, uuid.UUID) ([]messages.Message, error)

	SendOperatorWithFiles(context.Context, auth.Principal, uuid.UUID, *string, []messages.Upload, string) (messages.Message, error)
	OpenWebAttachment(context.Context, auth.Principal, uuid.UUID) (messages.Attachment, io.ReadCloser, error)
}

func (h *Handler) messageRoutes(r chi.Router) {
	r.Get("/api/tickets/{ticketId}/messages", h.listMessages)
	r.Post("/api/tickets/{ticketId}/messages", h.sendMessage)
	r.Get("/api/attachments/{attachmentId}/file", h.downloadAttachment)
}

func messageID(r *http.Request) (uuid.UUID, error) {
	id, err := uuid.Parse(chi.URLParam(r, "ticketId"))
	if err != nil || id == uuid.Nil {
		return uuid.Nil, messages.ErrValidation
	}
	return id, nil
}

func (h *Handler) listMessages(w http.ResponseWriter, r *http.Request) {
	id, err := messageID(r)
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	items, err := h.messages.List(r.Context(), principal(r), id)
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	out := make([]any, 0, len(items))
	for _, item := range items {
		out = append(out, messageDTO(item))
	}
	httpjson.Write(w, http.StatusOK, out)
}

func (h *Handler) sendMessage(w http.ResponseWriter, r *http.Request) {
	id, err := messageID(r)
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	var msg messages.Message
	if strings.HasPrefix(r.Header.Get("Content-Type"), "multipart/form-data") {
		var text string
		var files []messages.Upload
		text, files, err = parseMessageForm(w, r)
		if err == nil {
			msg, err = h.messages.SendOperatorWithFiles(r.Context(), principal(r), id, &text, files, r.PostForm.Get("format"))
		}
	} else if strings.HasPrefix(r.Header.Get("Content-Type"), "application/json") {
		var body struct {
			Text   string `json:"text"`
			Format string `json:"format"`
		}
		if err = decode(r, &body); err == nil {
			msg, err = h.messages.SendOperatorWithFiles(r.Context(), principal(r), id, &body.Text, nil, body.Format)
		}
	} else {
		err = messages.ErrValidation
	}
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	httpjson.Write(w, http.StatusCreated, messageDTO(msg))
}

func parseMessageForm(w http.ResponseWriter, r *http.Request) (string, []messages.Upload, error) {
	r.Body = http.MaxBytesReader(w, r.Body, 105<<20)
	if err := r.ParseMultipartForm(8 << 20); err != nil {
		return "", nil, messages.ErrValidation
	}
	defer func() { _ = r.MultipartForm.RemoveAll() }()
	if len(r.MultipartForm.Value["format"]) > 1 || len(r.MultipartForm.Value["text"]) != 1 || len(r.MultipartForm.File["files"]) > 5 {
		return "", nil, messages.ErrValidation
	}
	files := make([]messages.Upload, 0, len(r.MultipartForm.File["files"]))
	for _, header := range r.MultipartForm.File["files"] {
		if header.Size <= 0 || header.Size > 20<<20 {
			return "", nil, messages.ErrValidation
		}
		file, err := header.Open()
		if err != nil {
			return "", nil, messages.ErrValidation
		}
		data, err := io.ReadAll(io.LimitReader(file, (20<<20)+1))
		_ = file.Close()
		if err != nil || len(data) > 20<<20 {
			return "", nil, messages.ErrValidation
		}
		files = append(files, messages.Upload{FileName: header.Filename, Data: data})
	}
	return r.MultipartForm.Value["text"][0], files, nil
}

func (h *Handler) downloadAttachment(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(chi.URLParam(r, "attachmentId"))
	if err != nil || id == uuid.Nil {
		writeMessageError(w, r, messages.ErrValidation)
		return
	}
	a, file, err := h.messages.OpenWebAttachment(r.Context(), principal(r), id)
	if err != nil {
		writeMessageError(w, r, err)
		return
	}
	defer func() { _ = file.Close() }()
	w.Header().Set("Content-Type", a.MIMEType)
	w.Header().Set("Content-Length", strconv.FormatInt(a.FileSizeBytes, 10))
	w.Header().Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": a.FileName}))
	w.Header().Set("X-Content-Type-Options", "nosniff")
	if _, err = io.Copy(w, file); err != nil {
		h.logger.Error("attachment stream failed", "request_id", requestID(r), "attachment_id", id, "error", err)
	}
}

func messageDTO(m messages.Message) map[string]any {
	text := ""
	if m.Content != nil {
		text = *m.Content
	}
	attachments := make([]map[string]any, 0, len(m.Attachments))
	for _, a := range m.Attachments {
		attachments = append(attachments, map[string]any{"id": a.ID, "messageId": m.ID, "fileType": a.FileType,
			"fileUrl": "/api/attachments/" + a.ID.String() + "/file", "fileName": a.FileName, "fileSizeBytes": a.FileSizeBytes})
	}
	return map[string]any{"id": m.ID, "ticketId": m.TicketID, "senderType": m.SenderType,
		"senderUserId": m.SenderUserID, "senderName": m.SenderName, "text": text, "entities": m.Entities, "attachments": attachments,
		"isDelivered": m.DeliveryStatus == "delivered", "createdAt": m.CreatedAt}
}

func writeMessageError(w http.ResponseWriter, r *http.Request, err error) {
	if writeRichError(w, r, err) {
		return
	}
	switch {
	case errors.Is(err, messages.ErrForbidden):
		httpjson.Error(w, http.StatusForbidden, "ACCESS_DENIED", "Access denied", requestID(r), nil)
	case errors.Is(err, messages.ErrNotFound):
		httpjson.Error(w, http.StatusNotFound, "NOT_FOUND", "Ticket not found", requestID(r), nil)
	case errors.Is(err, messages.ErrValidation):
		httpjson.Error(w, http.StatusUnprocessableEntity, "VALIDATION_ERROR", "Request validation failed", requestID(r), nil)
	default:
		httpjson.Error(w, http.StatusServiceUnavailable, "SERVICE_UNAVAILABLE", "Service is temporarily unavailable", requestID(r), nil)
	}
}
