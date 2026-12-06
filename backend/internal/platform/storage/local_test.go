package storage

import (
	"context"
	"io"
	"os"
	"path/filepath"
	"testing"

	"github.com/google/uuid"
)

func TestLocalStoresPrivateFileAndRemovesIt(t *testing.T) {
	root := filepath.Join(t.TempDir(), "attachments")
	s, err := NewLocal(root)
	if err != nil {
		t.Fatal(err)
	}
	id := uuid.New()
	if err = s.Put(context.Background(), id, []byte("document")); err != nil {
		t.Fatal(err)
	}
	stat, err := os.Stat(filepath.Join(root, id.String()))
	if err != nil {
		t.Fatal(err)
	}
	if stat.Mode().Perm() != 0600 {
		t.Fatalf("file mode: %v", stat.Mode())
	}
	file, err := s.Open(context.Background(), id)
	if err != nil {
		t.Fatal(err)
	}
	data, err := io.ReadAll(file)
	_ = file.Close()
	if err != nil || string(data) != "document" {
		t.Fatalf("read: %q %v", data, err)
	}
	if err = s.Remove(context.Background(), id); err != nil {
		t.Fatal(err)
	}
	if _, err = os.Stat(filepath.Join(root, id.String())); !os.IsNotExist(err) {
		t.Fatalf("file remains: %v", err)
	}
}
