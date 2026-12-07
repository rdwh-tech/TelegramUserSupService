package realtime

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"time"

	rabbit "github.com/rabbitmq/amqp091-go"
)

type Consumer struct {
	url, exchange string
	processor     *Processor
	log           *slog.Logger
}

func NewConsumer(url, exchange string, processor *Processor, log *slog.Logger) (*Consumer, error) {
	if url == "" || exchange == "" || processor == nil {
		return nil, errors.New("realtime: invalid consumer configuration")
	}
	if log == nil {
		log = slog.Default()
	}
	return &Consumer{url: url, exchange: exchange, processor: processor, log: log.With("layer", "integration", "component", "realtime_consumer")}, nil
}

func (c *Consumer) Run(ctx context.Context) error {
	delay := time.Second
	for ctx.Err() == nil {
		err := c.consume(ctx)
		if ctx.Err() != nil {
			break
		}
		c.log.Warn("realtime broker disconnected", "error", err)
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(delay):
		}
		if delay < 30*time.Second {
			delay *= 2
			if delay > 30*time.Second {
				delay = 30 * time.Second
			}
		}
	}
	return nil
}

func (c *Consumer) consume(ctx context.Context) error {
	conn, err := rabbit.DialConfig(c.url, rabbit.Config{Heartbeat: 10 * time.Second, Dial: rabbit.DefaultDial(5 * time.Second)})
	if err != nil {
		return errors.New("realtime: broker connection failed")
	}
	defer func() { _ = conn.Close() }()
	ch, err := conn.Channel()
	if err != nil {
		return errors.New("realtime: broker channel failed")
	}
	defer func() { _ = ch.Close() }()
	if err = ch.ExchangeDeclare(c.exchange, "topic", true, false, false, false, nil); err != nil {
		return errors.New("realtime: event exchange unavailable")
	}
	if err = ch.ExchangeDeclare("support.dlx", "direct", true, false, false, false, nil); err != nil {
		return errors.New("realtime: dead-letter exchange unavailable")
	}
	if _, err = ch.QueueDeclare("api.realtime.dlq", true, false, false, false, nil); err != nil {
		return errors.New("realtime: dead-letter queue unavailable")
	}
	if err = ch.QueueBind("api.realtime.dlq", "api.realtime.dead", "support.dlx", false, nil); err != nil {
		return errors.New("realtime: dead-letter binding unavailable")
	}
	if _, err = ch.QueueDeclare("api.sla_events.dlq", true, false, false, false, nil); err != nil {
		return errors.New("realtime: SLA dead-letter queue unavailable")
	}
	if err = ch.QueueBind("api.sla_events.dlq", "api.sla_events.dlq", "support.dlx", false, nil); err != nil {
		return errors.New("realtime: SLA dead-letter binding unavailable")
	}
	slaQueue, err := ch.QueueDeclare("api.sla_events", true, false, false, false, rabbit.Table{
		"x-dead-letter-exchange": "support.dlx", "x-dead-letter-routing-key": "api.sla_events.dlq",
	})
	if err != nil {
		return errors.New("realtime: SLA queue unavailable")
	}
	if err = ch.QueueBind(slaQueue.Name, "api.sla.#", c.exchange, false, nil); err != nil {
		return errors.New("realtime: SLA binding unavailable")
	}
	queue, err := ch.QueueDeclare("", false, true, true, false, rabbit.Table{
		"x-dead-letter-exchange": "support.dlx", "x-dead-letter-routing-key": "api.realtime.dead",
	})
	if err != nil {
		return errors.New("realtime: notification queue unavailable")
	}
	for _, key := range []string{"analytics.ticket.*", "analytics.message.created", "realtime.#"} {
		if err = ch.QueueBind(queue.Name, key, c.exchange, false, nil); err != nil {
			return errors.New("realtime: notification binding unavailable")
		}
	}
	if err = ch.Qos(10, 0, false); err != nil {
		return errors.New("realtime: broker QoS unavailable")
	}
	if err = ch.Confirm(false); err != nil {
		return errors.New("realtime: broker confirms unavailable")
	}
	confirms := ch.NotifyPublish(make(chan rabbit.Confirmation, 1))
	deliveries, err := ch.Consume(queue.Name, "", false, true, false, false, nil)
	if err != nil {
		return errors.New("realtime: broker consumer unavailable")
	}
	slaDeliveries, err := ch.Consume(slaQueue.Name, "", false, false, false, false, nil)
	if err != nil {
		return errors.New("realtime: SLA consumer unavailable")
	}
	closed := conn.NotifyClose(make(chan *rabbit.Error, 1))
	attempts := make(map[string]int)
	for {
		select {
		case <-ctx.Done():
			return nil
		case brokerErr := <-closed:
			if brokerErr != nil {
				return fmt.Errorf("realtime: broker connection closed: %w", brokerErr)
			}
			return errors.New("realtime: broker connection closed")
		case delivery, ok := <-deliveries:
			if !ok {
				return errors.New("realtime: delivery channel closed")
			}
			if err = c.handle(ctx, ch, confirms, delivery, false, attempts); err != nil {
				return err
			}
		case delivery, ok := <-slaDeliveries:
			if !ok {
				return errors.New("realtime: SLA delivery channel closed")
			}
			if err = c.handle(ctx, ch, confirms, delivery, true, attempts); err != nil {
				return err
			}
		}
	}
}

func (c *Consumer) handle(ctx context.Context, ch *rabbit.Channel, confirms <-chan rabbit.Confirmation, delivery rabbit.Delivery, sla bool, attempts map[string]int) error {
	processErr := c.processor.Process(ctx, delivery.RoutingKey, delivery.Body)
	if processErr == nil && sla {
		processErr = c.fanout(ctx, ch, confirms, delivery)
	}
	if processErr == nil {
		delete(attempts, delivery.MessageId)
		return delivery.Ack(false)
	}
	if errors.Is(processErr, ErrInvalidEvent) {
		c.log.Warn("invalid realtime event", "routing_key", delivery.RoutingKey, "message_id", delivery.MessageId)
		return delivery.Nack(false, false)
	}
	attempts[delivery.MessageId]++
	if attempts[delivery.MessageId] >= 5 {
		c.log.Error("realtime event exhausted retries", "message_id", delivery.MessageId, "error", processErr)
		delete(attempts, delivery.MessageId)
		return delivery.Nack(false, false)
	}
	wait := time.Duration(1<<uint(attempts[delivery.MessageId]-1)) * time.Second
	select {
	case <-ctx.Done():
		return nil
	case <-time.After(wait):
	}
	return delivery.Nack(false, true)
}

func (c *Consumer) fanout(ctx context.Context, ch *rabbit.Channel, confirms <-chan rabbit.Confirmation, delivery rabbit.Delivery) error {
	if !strings.HasPrefix(delivery.RoutingKey, "api.sla.") {
		return ErrInvalidEvent
	}
	publishCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	if err := ch.PublishWithContext(publishCtx, c.exchange, "realtime."+strings.TrimPrefix(delivery.RoutingKey, "api."), false, false, rabbit.Publishing{
		ContentType: "application/json", DeliveryMode: rabbit.Persistent, MessageId: delivery.MessageId,
		Type: delivery.Type, CorrelationId: delivery.CorrelationId, Body: delivery.Body,
	}); err != nil {
		return err
	}
	select {
	case confirmation, ok := <-confirms:
		if !ok || !confirmation.Ack {
			return errors.New("realtime: broker did not confirm SLA fanout")
		}
		return nil
	case <-publishCtx.Done():
		return publishCtx.Err()
	}
}
