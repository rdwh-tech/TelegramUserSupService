package storage

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"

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
