//go:build integration

package miniapp_test

import (
	"bytes"
	"encoding/json"
	"github.com/go-chi/chi/v5"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/miniapp"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/storage"
	httpmini "github.com/rdwh-tech/TelegramUserSupService/internal/transport/miniapp"
	"mime/multipart"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestClientHTTP(t *testing.T) {
	s, p, ticket := miniapp.TestFixtureForHTTP(t)
	store, e := storage.NewLocal(t.TempDir())
	if e != nil {
		t.Fatal(e)
	}
	s.SetStorage(store)
	r := chi.NewRouter()
	httpmini.New(s, "").Routes(r)
	bearer := "Bearer staff"
	call := func(method, path, body, media string, status int) string {
		t.Helper()
		req := httptest.NewRequest(method, "https://support.test/api/miniapp/v1"+path, strings.NewReader(body))
		w := httptest.NewRecorder()
		req.Header.Set("Authorization", bearer)
		req.Header.Set("Origin", "https://support.test")
		req.Header.Set("Content-Type", media)
		req.Header.Set("Idempotency-Key", uuid.NewString())
		r.ServeHTTP(w, req)
		if w.Code != status || w.Header().Get("Cache-Control") != "no-store" {
			t.Fatal(path, w.Code, w.Body.String())
		}
		if strings.HasSuffix(path, "/file") && (w.Header().Get("X-Content-Type-Options") != "nosniff" || !strings.Contains(w.Header().Get("Content-Disposition"), "file.txt")) {
			t.Fatal(w.Header())
		}
		return w.Body.String()
	}
	call("GET", "/home", "", "", 401)
	data, _ := json.Marshal(map[string]string{"companyId": p.CompanyID.String(), "initData": miniapp.SignedLaunch(time.Now(), "http")})
	var sess miniapp.Session
	if e = json.Unmarshal([]byte(call("POST", "/session", string(data), "application/json", 200)), &sess); e != nil {
		t.Fatal(e)
	}
	bearer = "Bearer " + sess.AccessToken
	path := "/tickets/" + ticket.ID.String()
	for _, route := range []string{"/home", "/faq", "/announcements", path, path + "/messages?after=0"} {
		call("GET", route, "", "", 200)
	}
	for _, q := range []string{"before=0", "after=-1", "before=1&after=0", "limit=101", "limit=1&limit=2"} {
		call("GET", path+"/messages?"+q, "", "", 422)
	}
	call("GET", "/announcements?cursor=abc", "", "", 422)
	call("POST", "/tickets", "", "", 409)
	call("POST", path+"/reopen", `{"cycle":1}`, "application/json", 409)
	call("POST", path+"/rating", `{"cycle":1,"score":6}`, "application/json", 422)
	call("POST", path+"/messages", `{"cycle":1,"text":"hello"}`, "application/json", 201)
	var body bytes.Buffer
	form := multipart.NewWriter(&body)
	if e = form.WriteField("cycle", "1"); e != nil {
		t.Fatal(e)
	}
	part, e := form.CreateFormFile("files", "file.txt")
	if e != nil {
		t.Fatal(e)
	}
	if _, e = part.Write([]byte("example")); e != nil {
		t.Fatal(e)
	}
	if e = form.Close(); e != nil {
		t.Fatal(e)
	}
	var msg miniapp.Message
	if e = json.Unmarshal([]byte(call("POST", path+"/messages", body.String(), form.FormDataContentType(), 201)), &msg); e != nil || len(msg.Attachments) != 1 {
		t.Fatal(e)
	}
	if call("GET", "/attachments/"+msg.Attachments[0].ID.String()+"/file", "", "", 200) != "example" {
		t.Fatal("contents")
	}
}
