package messages

import (
	"context"
	"io"
	"net/http"
	"path/filepath"
	"strings"

	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
)

func validateUpload(upload Upload) (Attachment, error) {
	if len(upload.Data) == 0 || len(upload.Data) > 20*1024*1024 {
		return Attachment{}, ErrValidation
	}
	name := filepath.Base(upload.FileName)
	if name == "." || name == ".." || name == "" || len(name) > 255 {
		return Attachment{}, ErrValidation
	}
	ext := strings.ToLower(filepath.Ext(name))
	sniffed := http.DetectContentType(upload.Data)
	fileType, mime := "", ""
	switch ext {
	case ".jpg", ".jpeg":
		if sniffed == "image/jpeg" {
			fileType, mime = "photo", sniffed
		}
	case ".png":
		if sniffed == "image/png" {
			fileType, mime = "photo", sniffed
		}
	case ".webp":
		if sniffed == "image/webp" {
			fileType, mime = "photo", sniffed
		}
	case ".pdf":
		if sniffed == "application/pdf" {
			fileType, mime = "document", sniffed
		}
	case ".docx":
		if sniffed == "application/zip" {
			fileType, mime = "document", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
		}
	case ".txt":
		if strings.HasPrefix(sniffed, "text/plain") {
			fileType, mime = "document", "text/plain"
		}
	case ".zip":
		if sniffed == "application/zip" {
			fileType, mime = "document", sniffed
		}
	}
	if fileType == "" {
		return Attachment{}, ErrValidation
	}
	id := uuid.New()
	return Attachment{ID: id, FileType: fileType, FileName: name, MIMEType: mime, FileSizeBytes: int64(len(upload.Data)), StorageURL: id.String()}, nil
}

func (s *Service) cleanupFiles(ctx context.Context, ids []uuid.UUID) {
	if s.store == nil {
		return
	}
	for _, id := range ids {
		if err := s.store.Remove(ctx, id); err != nil {
			s.log.Warn("attachment cleanup failed", "attachment_id", id, "error", err)
		}
	}
}

func (s *Service) OpenWebAttachment(ctx context.Context, p auth.Principal, attachmentID uuid.UUID) (Attachment, io.ReadCloser, error) {
	companyID, err := webCompany(p)
	if err != nil {
		return Attachment{}, nil, err
	}
	return s.openAttachment(ctx, companyID, attachmentID, &p)
}

func (s *Service) OpenBotAttachment(ctx context.Context, companyID, attachmentID uuid.UUID) (Attachment, io.ReadCloser, error) {
	return s.openAttachment(ctx, companyID, attachmentID, nil)
}

func (s *Service) openAttachment(ctx context.Context, companyID, attachmentID uuid.UUID, p *auth.Principal) (Attachment, io.ReadCloser, error) {
	if companyID == uuid.Nil || attachmentID == uuid.Nil {
		return Attachment{}, nil, ErrValidation
	}
	if s.store == nil {
		return Attachment{}, nil, ErrNotFound
	}
	var a Attachment
	err := s.repo.WithinCompany(ctx, companyID, func(r Repository) error {
		var ticket Ticket
		var e error
		a, ticket, e = r.Attachment(ctx, companyID, attachmentID)
		if e != nil {
			return e
		}
		if p != nil && !canRead(*p, ticket) {
			return ErrForbidden
		}
		return nil
	})
	if err != nil {
		return Attachment{}, nil, err
	}
	file, err := s.store.Open(ctx, attachmentID)
	if err != nil {
		return Attachment{}, nil, err
	}
	return a, file, nil
}
