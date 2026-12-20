package miniapp

import (
	"context"
	"github.com/google/uuid"
	"github.com/rdwh-tech/TelegramUserSupService/internal/platform/database"
	"gorm.io/gorm"
	"slices"
)

type History struct {
	Ticket Ticket    `json:"ticket" gorm:"-"`
	Items  []Message `json:"items" gorm:"-"`
	Older  bool      `json:"hasOlder"`
	Newer  bool      `json:"hasNewer"`
}

func (s *Service) History(ctx context.Context, p ClientPrincipal, id uuid.UUID, before, after int64, limit int) (History, error) {
	var out History
	err := database.WithinCompany(ctx, s.db, p.CompanyID, func(tx *gorm.DB) error {
		// Every message insert and status change locks the same parent row.
		var e error
		out.Ticket, e = lookup(tx, p, id, "FOR SHARE OF t")
		if e != nil {
			return e
		}
		q := visible(tx, id).Limit(limit)
		if before > 0 {
			q = q.Where("dialog_seq < ?", before)
		}
		if after >= 0 {
			q = q.Where("dialog_seq > ?", after).Order("dialog_seq")
		} else {
			q = q.Order("dialog_seq DESC")
		}
		out.Items, e = project(q, tx)
		if e != nil {
			return e
		}
		if after < 0 {
			slices.Reverse(out.Items)
		}
		low, high := max(before, after), max(before, after)
		if n := len(out.Items); n > 0 {
			low, high = out.Items[0].Seq, out.Items[n-1].Seq
		}
		var flags struct{ Older, Newer bool }
		e = tx.Raw(`SELECT EXISTS(?) AS older,EXISTS(?) AS newer`,
			visible(tx, id).Select("1").Where("dialog_seq < ?", low), visible(tx, id).Select("1").Where("dialog_seq > ?", high)).Scan(&flags).Error
		out.Older, out.Newer = flags.Older, flags.Newer
		return e
	})
	return out, err
}
