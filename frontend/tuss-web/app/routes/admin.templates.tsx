import { useState, useRef } from "react";
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query";
import {
  Stack,
  Typography,
  TextField,
  Button,
  Alert,
  Tabs,
  Tab,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  LinearProgress,
} from "@mui/material";
import { RoleGuard } from "~/components/auth/RoleGuard";
import { useAuth } from "~/context/AuthContext";
import { templatesApi, templateError, type Template, type TemplateInput } from "~/api/templates";
import { TemplateList, Reload } from "~/components/shared/TemplateList";
import { FormatTools } from "~/components/shared/FormatTools";

export function meta() {
  return [{ title: "Шаблоны ответов — TUSS" }];
}
export default function TemplatesRoute() {
  const { user } = useAuth();
  return (
    <RoleGuard allowedRoles={["admin"]}>
      {user?.companyId && <Catalog key={user.companyId} companyId={user.companyId} />}
    </RoleGuard>
  );
}
interface Editor {
  original?: Template;
  draft: TemplateInput;
  key: string;
}
function Catalog({ companyId }: { companyId: string }) {
  const cache = useQueryClient();
  const input = useRef<HTMLTextAreaElement>(null);
  const [archive, setArchive] = useState(false);
  const [editor, setEditor] = useState<Editor>();
  const queryKey = ["templates", companyId];
  const list = useQuery({ queryKey: [...queryKey, archive], queryFn: () => templatesApi.list(archive) });
  const mutation = useMutation({
    mutationFn: ({ original, draft, key }: Editor) =>
      original ? templatesApi.replace({ ...original, ...draft }) : templatesApi.create(draft, key),
    onSuccess: () => {
      setEditor(undefined);
      void cache.invalidateQueries({ queryKey });
    },
    onError: () => {
      void list.refetch();
    },
  });
  function edit(item?: Template) {
    mutation.reset();
    setEditor({
      original: item,
      draft: { title: item?.title ?? "", category: item?.category ?? "", source: item?.source ?? "" },
      key: crypto.randomUUID(),
    });
  }
  function update(changes: Partial<TemplateInput>) {
    mutation.reset();
    setEditor((prev) => prev && { ...prev, draft: { ...prev.draft, ...changes }, key: crypto.randomUUID() });
  }
  const draft = editor?.draft;
  const latest = list.data?.find((t) => t.id === editor?.original?.id);
  const conflict = latest && latest.version !== editor?.original?.version;
  return (
    <Stack spacing={2} sx={{ maxWidth: 880, mx: "auto", pb: 5 }}>
      <Stack
        direction="row"
        sx={{ justifyContent: "space-between", alignItems: "center", gap: 1, flexWrap: "wrap" }}
      >
        <Typography variant="h5" sx={{ fontWeight: 700 }}>
          Шаблоны ответов
        </Typography>
        <Button variant="contained" disabled={mutation.isPending} onClick={() => edit()}>
          Создать шаблон
        </Button>
      </Stack>
      <Tabs
        value={Number(archive)}
        onChange={(_, n) => {
          mutation.reset();
          setArchive(Boolean(n));
        }}
      >
        <Tab label="Доступные" />
        <Tab label="Архив" />
      </Tabs>
      {mutation.isError && !editor && <Alert severity="error">{templateError(mutation.error)}</Alert>}
      {list.isLoading ? (
        <LinearProgress />
      ) : list.isError ? (
        <Reload reload={() => list.refetch()} />
      ) : (
        <TemplateList
          key={String(archive)}
          items={list.data ?? []}
          actions={(t) => (
            <>
              <Button disabled={mutation.isPending} onClick={() => edit(t)}>
                Изменить
              </Button>
              <Button
                disabled={mutation.isPending}
                onClick={() =>
                  mutation.mutate({
                    original: { ...t, archived: !t.archived },
                    draft: { title: t.title, category: t.category, source: t.source },
                    key: "",
                  })
                }
              >
                {archive ? "Восстановить" : "В архив"}
              </Button>
            </>
          )}
        />
      )}
      {editor && draft && (
        <Dialog open fullWidth onClose={() => !mutation.isPending && setEditor(undefined)}>
          <DialogTitle>{editor.original ? "Изменить шаблон" : "Новый шаблон"}</DialogTitle>
          <DialogContent dividers>
            <Stack spacing={2} sx={{ pt: 1 }}>
              {mutation.isError && <Alert severity="error">{templateError(mutation.error)}</Alert>}
              {conflict && (
                <Alert severity="warning">
                  Сохранена версия {latest.version} · {latest.title} · {latest.category}
                  <Typography sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                    {latest.source}
                  </Typography>
                  <Button onClick={() => setEditor({ ...editor, original: latest })}>
                    Оставить мой текст и принять новую версию за основу
                  </Button>
                </Alert>
              )}
              <TextField
                label="Название"
                required
                value={draft.title}
                onChange={(e) => update({ title: e.target.value })}
                slotProps={{ htmlInput: { maxLength: 100 } }}
              />
              <TextField
                label="Категория"
                required
                value={draft.category}
                onChange={(e) => update({ category: e.target.value })}
                slotProps={{ htmlInput: { maxLength: 60 } }}
              />
              <FormatTools
                template
                format="md1"
                target="message"
                input={input}
                value={draft.source}
                change={(source) => update({ source })}
              />
              <TextField
                multiline
                minRows={5}
                inputRef={input}
                label="Текст шаблона"
                required
                value={draft.source}
                onChange={(e) => update({ source: e.target.value })}
              />
            </Stack>
          </DialogContent>
          <DialogActions>
            <Button
              disabled={mutation.isPending}
              onClick={() => {
                mutation.reset();
                setEditor(undefined);
              }}
            >
              Отмена
            </Button>
            <Button
              variant="contained"
              disabled={
                conflict ||
                mutation.isPending ||
                !draft.title.trim() ||
                !draft.category.trim() ||
                !draft.source.trim() ||
                Array.from(draft.source).length > 4000
              }
              onClick={() => mutation.mutate(editor)}
            >
              Сохранить
            </Button>
          </DialogActions>
        </Dialog>
      )}
    </Stack>
  );
}
