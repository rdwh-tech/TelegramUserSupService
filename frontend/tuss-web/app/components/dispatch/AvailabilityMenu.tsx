import { useState } from "react";
import { Button, Menu, MenuItem, Checkbox, Divider, Typography } from "@mui/material";
import { labels, type Availability } from "~/api/dispatch";
import { useDispatchDesk } from "~/context/DispatchContext";

export function AvailabilityMenu() {
  const state = useDispatchDesk();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  if (!state?.desk) return null;
  const { presence: p, settings } = state.desk;
  const status = !p.online ? "Нет связи" : p.activeTicketId ? "Занят" : labels[p.availability];
  const left = settings.skipLimit - p.skipsUsed;
  return (
    <>
      <Button
        size="small"
        variant="outlined"
        color={p.availability === "available" ? "success" : "warning"}
        onClick={(e) => setAnchor(e.currentTarget)}
      >
        {status}
        {settings.mode === "auto" ? " · " + left + "/" + settings.skipLimit : ""}
      </Button>
      <Menu open={!!anchor} anchorEl={anchor} onClose={() => setAnchor(null)}>
        <Typography sx={{ px: 2, py: 1 }} variant="body2">
          {p.activeTicketId ? "После тикета · " + labels[p.availability] : "Статус оператора"}
          <br />
          Осталось пропусков · {left}
        </Typography>
        <Divider />
        {(Object.keys(labels) as Availability[]).map((value) => (
          <MenuItem
            key={value}
            selected={p.availability === value}
            disabled={state.pending}
            onClick={() => {
              state.change(value);
              setAnchor(null);
            }}
          >
            {labels[value]}
          </MenuItem>
        ))}
        <Divider />
        <MenuItem onClick={() => state.soundEnabled(!state.sound)}>
          <Checkbox checked={state.sound} size="small" />
          Звук предложения
        </MenuItem>
      </Menu>
    </>
  );
}
