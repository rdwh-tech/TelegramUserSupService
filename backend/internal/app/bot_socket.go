package app

import (
	"errors"
	"log/slog"
	"net"
	"net/http"
	"os"
	"time"
)

// The directory is owned by the API and mounted read-only in the supervisor.
func startBotSocket(path string, handler http.Handler, log *slog.Logger) (func(), error) {
	if info, err := os.Lstat(path); err == nil {
		if info.Mode()&os.ModeSocket == 0 {
			return nil, errors.New("bot socket path already occupied")
		}
		if err = os.Remove(path); err != nil {
			return nil, err
		}
	} else if !os.IsNotExist(err) {
		return nil, err
	}
	listener, err := net.Listen("unix", path)
	if err != nil {
		return nil, err
	}
	if err = os.Chmod(path, 0660); err != nil {
		_ = listener.Close()
		return nil, err
	}
	server := &http.Server{Handler: handler, ReadTimeout: 5 * time.Second, WriteTimeout: 5 * time.Second, IdleTimeout: 15 * time.Second}
	go func() {
		if err := server.Serve(listener); err != nil && !errors.Is(err, http.ErrServerClosed) {
			log.Error("bot socket stopped", "error", err)
		}
	}()
	return func() {
		if err := server.Close(); err != nil {
			log.Error("bot socket close failed", "error", err)
		}
	}, nil
}
