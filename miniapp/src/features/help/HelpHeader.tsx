import { IconButton, Stack, Typography } from "@mui/material";
import { M3Icon } from "../../ui/M3Icon";

export function HelpHeader({ title, onBack }: { title: string; onBack(): void }) {
  return (
    <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
      <IconButton aria-label="На главную" onClick={onBack} color="inherit"><M3Icon name="arrow_back" /></IconButton>
      <Typography variant="h5" component="h1" sx={{ fontWeight: 600 }}>{title}</Typography>
    </Stack>
  );
}
