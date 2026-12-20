import { Alert, Box, CircularProgress, Stack, Typography } from "@mui/material";
import { M3Button } from "./M3Button";
import { M3Icon } from "./M3Icon";

interface StateMessageProps {
  title: string;
  description?: string;
}

export function LoadingState({ title = "Загрузка…" }: { title?: string }) {
  return (
    <Stack role="status" spacing={2} sx={{ py: 4, alignItems: "center" }}>
      <CircularProgress size={32} />
      <Typography color="text.secondary">{title}</Typography>
    </Stack>
  );
}

export function ErrorState({ title, description, onRetry }: StateMessageProps & { onRetry?: () => void }) {
  return (
    <Stack spacing={2}>
      <Alert severity="error">
        <Typography sx={{ fontWeight: 600 }}>{title}</Typography>
        {description && <Typography variant="body2">{description}</Typography>}
      </Alert>
      {onRetry && <M3Button variant="contained" onClick={onRetry}>Повторить</M3Button>}
    </Stack>
  );
}

export function EmptyState({ title, description, icon = "support_agent" }: StateMessageProps & { icon?: string }) {
  return (
    <Stack spacing={1.5} sx={{ py: 4, alignItems: "center", textAlign: "center" }}>
      <Box color="text.secondary" aria-hidden="true"><M3Icon name={icon} size={48} /></Box>
      <Typography variant="h6" component="h1" sx={{ fontWeight: 600 }}>{title}</Typography>
      {description && <Typography color="text.secondary">{description}</Typography>}
    </Stack>
  );
}
