import { useState, useEffect, useRef } from "react";
import { Button, Paper, Stack, Typography, LinearProgress } from "@mui/material";
import { useQuery } from "@tanstack/react-query";
import { dispatchApi, type Offer } from "~/api/dispatch";

interface Props {
  offer: Offer;
  serverTime: string;
  pending: boolean;
  sound: boolean;
  decide: (action: "accept" | "skip") => void;
  refresh: () => void;
}
const minutes = (value?: number | null) => (value == null ? "—" : Math.ceil(value) + " мин");
function signal(id: string) {
  if (typeof AudioContext === "undefined" || sessionStorage.getItem("dispatch.last") === id) return;
  sessionStorage.setItem("dispatch.last", id);
  try {
    const audio = new AudioContext();
    const tone = audio.createOscillator(),
      gain = audio.createGain();
    gain.gain.value = 0.08;
    tone.connect(gain);
    gain.connect(audio.destination);
    tone.onended = () => void audio.close();
    tone.start();
    tone.stop(audio.currentTime + 0.18);
  } catch {
    /* Browser audio permission is optional. */
  }
}
export function OfferCard({ offer, serverTime, pending, sound, decide, refresh }: Props) {
  const { data } = useQuery({
    queryKey: ["offer-sla", offer.id],
    queryFn: () => dispatchApi.sla(offer.ticketId),
    retry: false,
  });
  const delta = Date.parse(offer.expiresAt) - Date.parse(serverTime);
  const [remaining, setRemaining] = useState(delta);
  const requested = useRef(false);
  useEffect(() => {
    if (sound) signal(offer.id);
  }, [offer.id, sound]);
  useEffect(() => {
    const deadline = performance.now() + delta;
    function tick() {
      const left = Math.max(0, deadline - performance.now());
      setRemaining(left);
      if (left === 0 && !requested.current) {
        requested.current = true;
        refresh();
      }
    }
    tick();
    const timer = setInterval(tick, 250);
    return () => clearInterval(timer);
  }, [delta, refresh]);
  return (
    <Paper
      elevation={10}
      role="region"
      aria-label="Предложение тикета"
      sx={{
        position: "fixed",
        right: 16,
        bottom: 16,
        width: 360,
        maxWidth: "calc(100vw - 32px)",
        zIndex: 1250,
        p: 2.5,
        borderRadius: 3,
      }}
    >
      <Stack spacing={1.5}>
        <Stack direction="row" sx={{ justifyContent: "space-between" }}>
          <Typography variant="h6">
            Тикет №{offer.ticketNumber} · {offer.level.toUpperCase()}
          </Typography>
          <Typography color="primary" variant="h6">
            {Math.ceil(remaining / 1000)} с
          </Typography>
        </Stack>
        <LinearProgress
          variant="determinate"
          value={Math.min(
            100,
            (100 * remaining) / (Date.parse(offer.expiresAt) - Date.parse(offer.offeredAt)),
          )}
        />
        <Typography variant="body2">
          До ответа по SLA · {minutes(data?.frt.remaining_working_minutes)}
          <br />
          До решения · {minutes(data?.ttr.remaining_working_minutes)}
        </Typography>
        {!offer.canSkip && (
          <Typography variant="caption">
            Пропуски закончились. Примите тикет, чтобы восстановить лимит.
          </Typography>
        )}
        <Stack direction="row" spacing={1}>
          <Button
            fullWidth
            variant="contained"
            disabled={pending || remaining <= 0}
            onClick={() => decide("accept")}
          >
            Принять
          </Button>
          {offer.canSkip && (
            <Button disabled={pending || remaining <= 0} onClick={() => decide("skip")}>
              Пропустить
            </Button>
          )}
        </Stack>
      </Stack>
    </Paper>
  );
}
