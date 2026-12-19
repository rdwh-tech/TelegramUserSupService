import { useMutation, useQuery } from "@tanstack/react-query";
import {
  Button,
  Dialog,
  DialogContent,
  DialogTitle,
  DialogActions,
  Alert,
  LinearProgress,
} from "@mui/material";
import { isAxiosError } from "axios";
import { templatesApi, templateError, type Template } from "~/api/templates";
import { TemplateList, Reload } from "~/components/shared/TemplateList";

interface Props {
  ticketId: string;
  close: () => void;
  insert: (source: string, missing: string[]) => void;
  refresh?: () => void;
}

export function TemplatePicker({ ticketId, close, insert, refresh }: Props) {
  const list = useQuery({
    queryKey: ["ticket-templates", ticketId],
    queryFn: () => templatesApi.list(),
    gcTime: 0,
  });
  const render = useMutation({ mutationFn: (item: Template) => templatesApi.render(ticketId, item) });
  function select(item: Template) {
    // Per-call callbacks are discarded when the dialog unmounts or the ticket changes.
    render.mutate(item, {
      onSuccess: ({ source, missing }) => {
        close();
        insert(source, missing);
      },
      onError: (err) => {
        if (isAxiosError(err) && [403, 404].includes(err.response?.status ?? 0)) refresh?.();
        else void list.refetch();
      },
    });
  }
  return (
    <Dialog open fullWidth onClose={close}>
      <DialogTitle>Шаблоны ответов</DialogTitle>
      <DialogContent dividers>
        {render.error && <Alert severity="error">{templateError(render.error)}</Alert>}
        {list.isLoading ? (
          <LinearProgress />
        ) : list.isError ? (
          <Reload reload={() => list.refetch()} />
        ) : (
          <TemplateList
            items={list.data ?? []}
            actions={(item) => (
              <Button disabled={render.isPending} onClick={() => select(item)}>
                Вставить
              </Button>
            )}
          />
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={close}>Отмена</Button>
      </DialogActions>
    </Dialog>
  );
}
