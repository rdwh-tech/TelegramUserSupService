package miniapp

import (
	"errors"
	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	api "github.com/rdwh-tech/TelegramUserSupService/internal/miniapp"
	"io"
	"mime"
	"net/http"
	"strconv"
)

type input struct {
	Cycle int
	Text  string
	Files []messages.Upload `json:"-"`
}

func parse(w http.ResponseWriter, r *http.Request, in *input) error {
	media, _, e := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if e != nil {
		return api.Invalid
	}
	if media == "application/json" {
		return decode(w, r, in)
	}
	if media != "multipart/form-data" {
		return api.Invalid
	}
	r.Body = http.MaxBytesReader(w, r.Body, 105<<20)
	reader, e := r.MultipartReader()
	if e != nil {
		return api.Invalid
	}
	seen := map[string]bool{}
	for {
		part, e := reader.NextPart()
		if e == io.EOF {
			break
		}
		if e != nil {
			return e
		}
		name := part.FormName()
		_, params, e := mime.ParseMediaType(part.Header.Get("Content-Disposition"))
		if e != nil {
			return api.Invalid
		}
		limit := int64(16000)
		if name == "files" {
			if len(in.Files) >= 5 || params["filename"] == "" {
				return api.Invalid
			}
			limit = 20 << 20
		} else if seen[name] || params["filename"] != "" {
			return api.Invalid
		}
		seen[name] = true
		data, e := io.ReadAll(io.LimitReader(part, limit+1))
		if e != nil {
			return e
		}
		if int64(len(data)) > limit {
			return api.Fault("PAYLOAD_TOO_LARGE")
		}
		switch name {
		case "cycle":
			in.Cycle, e = strconv.Atoi(string(data))
			if e != nil {
				return api.Invalid
			}
		case "text":
			in.Text = string(data)
		case "files":
			in.Files = append(in.Files, messages.Upload{FileName: params["filename"], Data: data})
		default:
			return api.Invalid
		}
	}
	if len(in.Files) == 0 {
		return api.Invalid
	}
	return nil
}
func (h *Handler) send(w http.ResponseWriter, r *http.Request) {
	var in input
	if e := parse(w, r, &in); e != nil || in.Cycle < 1 {
		var large *http.MaxBytesError
		if errors.As(e, &large) || e == api.Fault("PAYLOAD_TOO_LARGE") {
			e = api.Fault("PAYLOAD_TOO_LARGE")
		} else if e != api.Fault("INVALID_REQUEST") {
			e = api.Invalid
		}
		respond(w, r, 0, nil, e)
		return
	}
	out, e := h.service.Send(r.Context(), principal(r), command(r, in.Cycle), in.Text, in.Files)
	respond(w, r, 201, out, e)
}
func (h *Handler) download(w http.ResponseWriter, r *http.Request) {
	id, _ := uuid.Parse(chi.URLParam(r, "attachmentId"))
	name, file, e := h.service.Download(r.Context(), principal(r), id)
	if e != nil {
		respond(w, r, 0, nil, e)
		return
	}
	defer func() { _ = file.Close() }()
	w.Header().Set("Content-Type", "application/octet-stream")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": name}))
	_, _ = io.Copy(w, file)
}
func cursors(r *http.Request) (int64, int64, error) {
	q := r.URL.Query()
	if q.Has("before") && q.Has("after") {
		return 0, 0, api.Invalid
	}
	if q.Has("before") {
		v, e := strconv.ParseInt(q.Get("before"), 10, 64)
		if e != nil || v < 1 {
			return 0, 0, api.Invalid
		}
		return v, -1, nil
	}
	if q.Has("after") {
		v, e := strconv.ParseInt(q.Get("after"), 10, 64)
		if e != nil || v < 0 {
			return 0, 0, api.Invalid
		}
		return 0, v, nil
	}
	return 0, -1, nil
}
func (h *Handler) history(w http.ResponseWriter, r *http.Request) {
	limit, e := page(r)
	before, after, err := cursors(r)
	if e != nil || err != nil {
		respond(w, r, 0, nil, api.Invalid)
		return
	}
	out, e := h.service.History(r.Context(), principal(r), ticketID(r), before, after, limit)
	respond(w, r, 200, out, e)
}
