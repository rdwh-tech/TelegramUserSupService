# Rich text and reply templates

Version 10 keeps the existing visible text columns. Formatting is a snapshot of UTF-16 ranges, so template edits never change a sent message. Only editable settings and idempotent campaigns need the original Markdown. Template lookups run in company transactions with RLS. Archived titles can be reused.

Roll out readers before writers. For an application rollback keep version 10 and disable formatted writes. A physical rollback requires a backup and stopping writers. Run migrations/0010_rich_text.down.sql only on version 10. It discards templates, first names, sources and ranges but retains visible messages.
