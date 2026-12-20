import { useState, type ReactNode } from "react";
import { Stack, Typography, TextField, MenuItem, Paper, Chip, Button, Alert } from "@mui/material";
import type { Template } from "~/api/templates";

export function TemplateList({ items, actions }: { items: Template[]; actions: (t: Template) => ReactNode }) {
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const categories = Array.from(new Set(items.map((item) => item.category)));
  const active = categories.includes(category) ? category : "";
  const filtered = items.filter(
    (t) => (!active || t.category === active) && t.title.toLowerCase().includes(query.trim().toLowerCase()),
  );
  return (
    <Stack spacing={1.5}>
      <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
        <TextField
          fullWidth
          label="Поиск по названию"
          size="small"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <TextField
          select
          size="small"
          label="Категория"
          sx={{ minWidth: 180 }}
          value={active}
          onChange={(e) => setCategory(e.target.value)}
        >
          <MenuItem value="">Все категории</MenuItem>
          {categories.map((c) => (
            <MenuItem key={c} value={c}>
              {c}
            </MenuItem>
          ))}
        </TextField>
      </Stack>
      {filtered.length === 0 && (
        <Alert severity="info">{items.length ? "Совпадений нет" : "Здесь пока нет шаблонов"}</Alert>
      )}
      {filtered.map((t) => (
        <Paper variant="outlined" key={t.id} sx={{ p: 2 }}>
          <Stack spacing={1}>
            <Stack direction="row" sx={{ alignItems: "center", flexWrap: "wrap", gap: 1 }}>
              <Typography variant="subtitle1" sx={{ fontWeight: 600, overflowWrap: "anywhere" }}>
                {t.title}
              </Typography>
              <Chip size="small" label={t.category} />
            </Stack>
            <Typography
              variant="body2"
              color="text.secondary"
              sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 96, overflow: "auto" }}
            >
              {t.source}
            </Typography>
            <Stack direction="row" sx={{ justifyContent: "flex-end", flexWrap: "wrap" }}>
              {actions(t)}
            </Stack>
          </Stack>
        </Paper>
      ))}
    </Stack>
  );
}
export function Reload({ reload }: { reload: () => void }) {
  return (
    <Alert severity="error" action={<Button onClick={reload}>Повторить</Button>}>
      Не удалось загрузить шаблоны
    </Alert>
  );
}
