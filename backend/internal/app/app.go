package app

import (
	"context"
	"errors"
	"github.com/rdwh-tech/TelegramUserSupService/internal/dispatch"
	"github.com/rdwh-tech/TelegramUserSupService/internal/miniapp"
	minitransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/miniapp"
	"log/slog"
	"net"
	"net/http"
	"os"
	"time"

	"github.com/rdwh-tech/TelegramUserSupService/internal/auth"
	"github.com/rdwh-tech/TelegramUserSupService/internal/broadcasts"
	"github.com/rdwh-tech/TelegramUserSupService/internal/companies"
	"github.com/rdwh-tech/TelegramUserSupService/internal/messages"
	platformamqp "github.com/rdwh-tech/TelegramUserSupService/internal/platform/amqp"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/config"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/outbox"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/storage"
	"github.com/rdwh-tech/TelegramUserSupService/internal/realtime"
	"github.com/rdwh-tech/TelegramUserSupService/internal/staff"
	"github.com/rdwh-tech/TelegramUserSupService/internal/tickets"
	bottransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/bot"
	webtransport "github.com/rdwh-tech/TelegramUserSupService/internal/transport/web"
)

func Run(ctx context.Context, cfg *config.Config) error {
	logger := slog.Default()
	db, err := database.Open(ctx, cfg.Db)
	if err != nil {
		return err
	}
	sqlDb, err := db.DB.DB()
	if err != nil {
		return err
	}
	defer func() {
		if err := sqlDb.Close(); err != nil {
			logger.Error("database close failed", "error", err)
		}
	}()
	var miniHandler *minitransport.Handler
	var miniService *miniapp.Service
	var dispatcher *dispatch.Service
	var authHandler *webtransport.Handler
	var botHandler *bottransport.Handler
	var realtimeHub *realtime.Hub
	var realtimeProcessor *realtime.Processor
	if cfg.Auth.Secret != "" {
		authCfg := auth.DefaultConfig(cfg.Auth.Secret)
		if cfg.Auth.JWTIssuer != "" {
			authCfg.Issuer = cfg.Auth.JWTIssuer
		}
		if cfg.Auth.JWTAudience != "" {
			authCfg.Audience = cfg.Auth.JWTAudience
		}
		if cfg.Auth.AccessTTL > 0 {
			authCfg.AccessTTL = cfg.Auth.AccessTTL
		}
		if cfg.Auth.RefreshTTL > 0 {
			authCfg.RefreshTTL = cfg.Auth.RefreshTTL
		}
		if cfg.Auth.IdleTTL > 0 {
			authCfg.IdleTTL = cfg.Auth.IdleTTL
		}
		if cfg.Auth.LoginWindow > 0 {
			authCfg.LoginWindow = cfg.Auth.LoginWindow
		}
		if cfg.Auth.LoginMaxFailures > 0 {
			authCfg.LoginMaxFailures = cfg.Auth.LoginMaxFailures
		}
		if cfg.Auth.LoginLock > 0 {
			authCfg.LoginLock = cfg.Auth.LoginLock
		}
		if cfg.Auth.CodeWindow > 0 {
			authCfg.CodeWindow = cfg.Auth.CodeWindow
		}
		if cfg.Auth.CodeMaxFailures > 0 {
			authCfg.CodeMaxFailures = cfg.Auth.CodeMaxFailures
		}
		if cfg.Auth.CodeLock > 0 {
			authCfg.CodeLock = cfg.Auth.CodeLock
		}
		authRepo, initErr := auth.NewPostgresRepository(db.DB, logger)
		if initErr != nil {
			return errors.New("initialize auth repository")
		}
		authService, initErr := auth.NewService(authRepo, authCfg, logger)
		if initErr != nil {
			return errors.New("initialize auth service: invalid configuration")
		}
		companyRepo, initErr := companies.NewPostgresRepository(db.DB, logger)
		if initErr != nil {
			return errors.New("initialize companies repository")
		}
		companyService, initErr := companies.NewService(companyRepo, authService, logger)
		if initErr != nil {
			return errors.New("initialize companies service")
		}
		staffRepo, initErr := staff.NewPostgresRepository(db.DB, logger)
		if initErr != nil {
			return errors.New("initialize staff repository")
		}
		staffService, initErr := staff.NewService(staffRepo, authService, staff.Config{Window: authCfg.CodeWindow, MaxFailures: authCfg.CodeMaxFailures, Lock: authCfg.CodeLock}, logger)
		if initErr != nil {
			return errors.New("initialize staff service")
		}
		managementService, initErr := staff.NewManagementService(staffRepo, logger)
		if initErr != nil {
			return errors.New("initialize staff management service")
		}
		ticketRepo, initErr := tickets.NewPostgresRepository(db.DB, logger)
		if initErr != nil {
			return errors.New("initialize tickets repository")
		}
		ticketService, initErr := tickets.NewService(ticketRepo, logger)
		if initErr != nil {
			return errors.New("initialize tickets service")
		}
		messageRepo, initErr := messages.NewPostgresRepository(db.DB, logger)
		if initErr != nil {
			return errors.New("initialize messages repository")
		}
		messageService, initErr := messages.NewService(messageRepo, logger)
		if initErr != nil {
			return errors.New("initialize messages service")
		}
		broadcastRepo, initErr := broadcasts.NewPostgresRepository(db.DB, logger)
		if initErr != nil {
			return errors.New("initialize broadcast repository")
		}
		broadcastService, initErr := broadcasts.NewService(broadcastRepo, logger)
		if initErr != nil {
			return errors.New("initialize broadcast service")
		}
		fileStore, initErr := storage.NewLocal(cfg.AttachmentStoragePath)
		if initErr != nil {
			return errors.New("initialize attachment storage")
		}
		messageService.SetFileStore(fileStore)
		verifier, initErr := companies.NewTelegramVerifier(&http.Client{Timeout: 5 * time.Second}, "https://api.telegram.org", logger)
		if initErr != nil {
			return errors.New("initialize Telegram verifier")
		}
		settingsService, initErr := companies.NewSettingsService(companyRepo, verifier, cfg.Auth.Secret, logger)
		if initErr != nil {
			return errors.New("initialize company settings service")
		}
		if cfg.BotSocket != "" {
			runtime := companies.NewBotRuntime(companyRepo, settingsService)
			ticketService.SetBotCredentials(runtime)
			stop, err := startBotSocket(cfg.BotSocket, bottransport.PrivateHandler(runtime), logger)
			if err != nil {
				return err
			}
			defer stop()
		}
		fileSource, initErr := messages.NewTelegramFileSource(settingsService, &http.Client{Timeout: 15 * time.Second}, "https://api.telegram.org")
		if initErr != nil {
			return errors.New("initialize Telegram file source")
		}
		messageService.SetClientFileSource(fileSource)
		authHandler = webtransport.NewHandlerWithManagement(authService, companyService, staffService, ticketService, settingsService, managementService, logger)
		botHandler = bottransport.NewHandlerWithSettings(ticketService, settingsService, logger)
		dispatcher = dispatch.New(db.DB)
		dispatcher.Bind(ticketService.AssignReserved, managementService.ReleaseAssigned)
		authHandler.SetDispatch(dispatcher)
		miniService = miniapp.New(db.DB, settingsService)
		miniService.SetStorage(fileStore)
		miniHandler = minitransport.New(miniService, os.Getenv("MINIAPP_TRUSTED_PROXY"))
		authHandler.SetTemplateService(companies.NewTemplates(companyRepo))
		authHandler.SetMessageService(messageService)
		botHandler.SetMessageService(messageService)
		authHandler.SetBroadcastService(broadcastService)
		botHandler.SetBroadcastService(broadcastService)
		realtimeRepo, initErr := realtime.NewPostgresRepository(db.DB, logger)
		if initErr != nil {
			return errors.New("initialize realtime repository")
		}
		realtimeHub, initErr = realtime.NewHub(authService, realtimeRepo, logger)
		if initErr != nil {
			return errors.New("initialize websocket hub")
		}
		realtimeProcessor, initErr = realtime.NewProcessor(realtimeRepo, realtimeHub, logger)
		if initErr != nil {
			return errors.New("initialize realtime processor")
		}
	}
	if realtimeHub != nil {
		defer realtimeHub.Close()
	}

	listener, err := net.Listen("tcp", cfg.Server.HTTPAddr)
	if err != nil {
		return errors.New("listen: address unavailable")
	}
	var realtimeHandler http.Handler
	if realtimeHub != nil {
		realtimeHandler = realtimeHub
	}
	server := &http.Server{
		Handler: NewRouterWithRealtime(func(readyCtx context.Context) error {
			return database.Ready(readyCtx, db)
		}, cfg.Server.ReadinessTimeout, logger, authHandler, botHandler, realtimeHandler, miniHandler),
		ReadHeaderTimeout: cfg.Server.ReadHeaderTimeout,
		IdleTimeout:       cfg.Server.IdleTimeout,
	}

	runCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	if miniService != nil {
		done := make(chan struct{})
		go func() {
			defer close(done)
			tick := time.NewTicker(time.Hour)
			defer tick.Stop()
			for {
				select {
				case <-runCtx.Done():
					return
				case <-tick.C:
					if miniService.Cleanup(runCtx) != nil {
						logger.Warn("miniapp cleanup failed")
					}
				}
			}
		}()
		defer func() { cancel(); <-done }()
	}
	if dispatcher != nil {
		done := make(chan struct{})
		go func() { defer close(done); dispatcher.Run(runCtx, logger) }()
		defer func() { cancel(); <-done }()
	}
	var workerResult chan error
	var consumerResult chan error
	if cfg.Rabbit.URL != "" {
		store, err := outbox.NewStore(db.DB)
		if err != nil {
			_ = listener.Close()
			return err
		}
		publisher, err := platformamqp.NewPublisher(cfg.Rabbit.URL, cfg.Rabbit.Exchange, cfg.Rabbit.ConnectTimeout)
		if err != nil {
			_ = listener.Close()
			return err
		}
		worker, err := outbox.NewWorker(store, publisher, outbox.WorkerConfig{
			BatchSize: cfg.Outbox.BatchSize, PollInterval: cfg.Outbox.PollInterval,
			LeaseDuration: cfg.Outbox.LeaseDuration, PublishTimeout: cfg.Outbox.PublishTimeout,
			MaxAttempts: cfg.Outbox.MaxAttempts, RetryBase: cfg.Outbox.RetryBase, RetryMax: cfg.Outbox.RetryMax,
		})
		if err != nil {
			_ = listener.Close()
			return err
		}
		workerResult = make(chan error, 1)
		go func() {
			workerResult <- worker.Run(runCtx)
			cancel()
		}()
		if realtimeProcessor != nil {
			consumer, initErr := realtime.NewConsumer(cfg.Rabbit.URL, cfg.Rabbit.Exchange, realtimeProcessor, logger)
			if initErr != nil {
				_ = listener.Close()
				return initErr
			}
			consumerResult = make(chan error, 1)
			go func() { consumerResult <- consumer.Run(runCtx) }()
		}
	}

	serveErr := serve(runCtx, server, listener, cfg.Server.ShutdownTimeout)
	cancel()
	if workerResult != nil {
		workerErr := <-workerResult
		if workerErr != nil {
			return workerErr
		}
	}
	if consumerResult != nil {
		if consumerErr := <-consumerResult; consumerErr != nil {
			return consumerErr
		}
	}
	return serveErr
}
