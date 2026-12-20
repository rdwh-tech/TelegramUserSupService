package storage

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/google/uuid"
)

type Local struct{ root string }

func NewLocal(root string) (*Local, error) {
	if root == "" {
		return nil, errors.New("storage root is required")
	}
	if err := os.MkdirAll(root, 0700); err != nil {
		return nil, err
	}
	return &Local{root: root}, nil
}

func (s *Local) path(id uuid.UUID) string { return filepath.Join(s.root, id.String()) }

func (s *Local) Put(ctx context.Context, id uuid.UUID, data []byte) error {
	if id == uuid.Nil || len(data) == 0 {
		return errors.New("invalid attachment")
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	temp, err := os.CreateTemp(s.root, ".upload-*")
	if err != nil {
		return err
	}
	defer func() { _ = os.Remove(temp.Name()) }()
	if err = temp.Chmod(0600); err != nil {
		_ = temp.Close()
		return err
	}
	if _, err = temp.Write(data); err != nil {
		_ = temp.Close()
		return err
	}
	if err = temp.Sync(); err != nil {
		_ = temp.Close()
		return err
	}
	if err = temp.Close(); err != nil {
		return err
	}
	return os.Rename(temp.Name(), s.path(id))
}

func (s *Local) Open(ctx context.Context, id uuid.UUID) (io.ReadCloser, error) {
	if id == uuid.Nil {
		return nil, errors.New("invalid attachment")
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	return os.Open(s.path(id))
}

func (s *Local) Remove(ctx context.Context, id uuid.UUID) error {
	if id == uuid.Nil {
		return errors.New("invalid attachment")
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	err := os.Remove(s.path(id))
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}

// Stage records pending uploads separately so a crash cannot leave an
// untracked object. Only staged objects are eligible for reconciliation.
func (s *Local) Stage(ctx context.Context, id uuid.UUID, data []byte) error {
	marker := filepath.Join(s.root, ".mini-"+id.String())
	if err := os.WriteFile(marker, nil, 0600); err != nil {
		return err
	}
	return s.Put(ctx, id, data)
}
func (s *Local) Finish(id uuid.UUID, keep bool) error {
	if !keep {
		if err := s.Remove(context.Background(), id); err != nil {
			return err
		}
	}
	return os.Remove(filepath.Join(s.root, ".mini-"+id.String()))
}
func (s *Local) Reconcile(ctx context.Context, before time.Time, exists func(uuid.UUID) (bool, error)) error {
	entries, err := os.ReadDir(s.root)
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		name := entry.Name()
		if !strings.HasPrefix(name, ".mini-") && !strings.HasPrefix(name, ".upload-") {
			continue
		}
		info, e := entry.Info()
		if e != nil || !info.Mode().IsRegular() || !info.ModTime().Before(before) {
			continue
		}
		if strings.HasPrefix(name, ".upload-") {
			if e = os.Remove(filepath.Join(s.root, name)); e != nil {
				return e
			}
			continue
		}
		id, e := uuid.Parse(strings.TrimPrefix(name, ".mini-"))
		if e != nil {
			continue
		}
		keep, e := exists(id)
		if e != nil {
			return e
		}
		if e = s.Finish(id, keep); e != nil {
			return e
		}
	}
	return nil
}
