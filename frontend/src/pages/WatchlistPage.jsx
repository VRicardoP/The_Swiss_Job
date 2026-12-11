import { useState, useMemo } from "react";
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query";
import {
  GraduationCap,
  Flame,
  Mail,
  ExternalLink,
  FileText,
  Calendar,
  ChevronRight,
  Loader2,
  Search,
} from "lucide-react";
import { matchApi, watchlistApi } from "../config/api";
import { useMatchFacets } from "../hooks/useMatch";
import { filterMatchesByText } from "../utils/matchText";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Input,
  QueryState,
  PageHeader,
  Skeleton,
  cn,
} from "../components/ui";

// State machine de candidatura — orden y etiquetas.
const STATES = [
  { id: "detected",         label: "Detected",      tone: "bg-ink-200" },
  { id: "reviewed",         label: "Reviewed",      tone: "bg-info" },
  { id: "drafted",          label: "Draft",         tone: "bg-warning" },
  { id: "sent",             label: "Sent",          tone: "bg-info" },
  { id: "awaiting",         label: "Awaiting",      tone: "bg-warning" },
  { id: "followup_due",     label: "Follow-up",     tone: "bg-warning" },
  { id: "interview",        label: "Interview",     tone: "bg-swiss-red" },
  { id: "closed_positive",  label: "Closed +",      tone: "bg-success" },
  { id: "closed_negative",  label: "Closed −",      tone: "bg-error" },
];

const NEXT = {
  detected:        "reviewed",
  reviewed:        "drafted",
  drafted:         "sent",
  sent:            "awaiting",
  awaiting:        "followup_due",
  followup_due:    "interview",
  interview:       "closed_positive",
};


export default function WatchlistPage() {
  const qc = useQueryClient();
  const [statusFilter, setStatusFilter] = useState("all");
  const [text, setText] = useState("");
  const [openDraft, setOpenDraft] = useState(null); // job_hash with open drawer
  // A-54: el fallo de la descarga se pintaba con un `alert()` bloqueante.
  const [icsError, setIcsError] = useState(null);

  // DT-148 A12: la watchlist se derivaba de los 500 matches MEJOR PUNTUADOS y
  // se filtraba en el cliente (`.filter(m => m.school_id)`), así que un
  // colegio por debajo del puesto 500 no existía para esta página. El core ya
  // sirve la faceta `__watchlist`: cuando está disponible se le pide a él y no
  // se filtra nada local. Sin facetas se conserva el recorrido anterior.
  const facets = useMatchFacets();
  const conFacetas = facets.isSuccess;
  // Consistente con useMatch.js: queryKey con { limit, offset } para que
  // invalidaciones genéricas con prefix ["match-results"] alcancen también.
  const watchlistQueryArgs = useMemo(
    () =>
      conFacetas
        ? { limit: 500, offset: 0, category: "__watchlist", translate: false }
        : { limit: 500, offset: 0, translate: false },
    [conFacetas],
  );
  // A-31 / DT-148 A18-03: la query se expone ENTERA, no sólo `data` e
  // `isLoading`. Sin `isError`, un fallo de red se pintaba con el mensaje del
  // vacío —«Aún no hay vacantes en la watchlist»— y el usuario no reintentaba,
  // porque creía que no había nada.
  const resultsQuery = useQuery({
    queryKey: ["match-results", watchlistQueryArgs],
    queryFn: () => matchApi.getResults(watchlistQueryArgs),
  });
  const { data: results } = resultsQuery;

  const watchlist = useMemo(() => {
    const servidas = results?.data ?? [];
    const all = conFacetas ? servidas : servidas.filter((m) => m.school_id);
    return [...all].sort(
      (a, b) =>
        b.score_final + (b.urgency_score || 0) -
        (a.score_final + (a.urgency_score || 0)),
    );
  }, [results, conFacetas]);

  // #101: búsqueda en cliente; la watchlist ya está entera (hasta 500).
  const shown = useMemo(() => filterMatchesByText(watchlist, text), [watchlist, text]);

  const byStatus = useMemo(() => {
    const m = new Map();
    for (const r of shown) {
      const s = r.application_status || "detected";
      if (!m.has(s)) m.set(s, []);
      m.get(s).push(r);
    }
    return m;
  }, [shown]);

  const visible =
    statusFilter === "all"
      ? shown
      : byStatus.get(statusFilter) ?? [];

  const setStatus = useMutation({
    mutationFn: ({ jobHash, status }) => watchlistApi.setStatus(jobHash, status),
    // Invalidación con prefix para cubrir todas las páginas de match-results
    // (este, useMatch.js con {limit, offset}, etc.).
    onSuccess: () => qc.invalidateQueries({ queryKey: ["match-results"] }),
  });

  const generateDraft = useMutation({
    mutationFn: ({ jobHash }) => watchlistApi.generateDraft(jobHash),
    onSuccess: (data, vars) => {
      qc.invalidateQueries({ queryKey: ["match-results"] });
      // DT-148 A13: el drawer monta con la clave ["draft", hash], que seguía
      // cacheada y fresca — tras «Re-generar» se veía el borrador ANTERIOR.
      qc.invalidateQueries({ queryKey: ["draft", vars.jobHash] });
      setOpenDraft(vars.jobHash);
    },
  });

  async function downloadIcs(jobHash) {
    setIcsError(null);
    try {
      const blob = await watchlistApi.downloadIcs(jobHash);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `swissjob-${jobHash}.ics`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      console.error("Failed to download .ics:", err);
      setIcsError("Could not download the calendar file. Your session may have expired.");
    }
  }

  return (
    <div className="mx-auto max-w-5xl px-4 py-6 sm:px-6 sm:py-8">
      <PageHeader
        eyebrow="School watchlist"
        title="Application tracking"
        description="A closed list of Swiss schools. Each vacancy includes application context (who to write to, which template to use)."
      />

      {icsError && (
        <p role="alert" className="mb-4 text-sm text-error">
          {icsError}
        </p>
      )}

      <div className="mb-4">
        <Input
          type="search"
          label="Search the watchlist"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Title, school or location"
          leftIcon={<Search className="h-4 w-4" />}
          maxLength={200}
        />
      </div>

      {/* Filtro por estado */}
      <div className="mb-4 flex flex-wrap gap-2">
        <FilterPill
          active={statusFilter === "all"}
          label="All"
          count={shown.length}
          onClick={() => setStatusFilter("all")}
        />
        {STATES.map((s) => {
          const count = (byStatus.get(s.id) ?? []).length;
          if (count === 0) return null;
          return (
            <FilterPill
              key={s.id}
              active={statusFilter === s.id}
              label={s.label}
              count={count}
              tone={s.tone}
              onClick={() => setStatusFilter(s.id)}
            />
          );
        })}
      </div>

      <QueryState
        query={resultsQuery}
        tieneDatos={visible.length > 0}
        cargando={
          <div className="space-y-3">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-32 w-full" />
            ))}
          </div>
        }
        vacio={
          text.trim() ? (
            <EmptyState
              icon={Search}
              title="No vacancies match your search"
              description="Try another title, school or location."
            />
          ) : (
            <EmptyState
              icon={GraduationCap}
              title="No vacancies in the watchlist yet"
              description="New vacancies from the watched Swiss schools will appear here."
            />
          )
        }
      >
        <div className="space-y-3">
          {visible.map((m) => (
            <WatchlistRow
              key={m.id}
              match={m}
              onAdvance={() => {
                const next = NEXT[m.application_status ?? "detected"];
                if (next) setStatus.mutate({ jobHash: m.job_hash, status: next });
              }}
              onDraft={() => generateDraft.mutate({ jobHash: m.job_hash })}
              onIcs={() => downloadIcs(m.job_hash)}
              draftLoading={
                generateDraft.isPending && generateDraft.variables?.jobHash === m.job_hash
              }
              draftOpen={openDraft === m.job_hash}
              onCloseDraft={() => setOpenDraft(null)}
            />
          ))}
        </div>
      </QueryState>
    </div>
  );
}

function FilterPill({ active, label, count, tone, onClick }) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors",
        active
          ? "border-ink bg-ink text-text-inverse"
          : "border-border bg-surface text-text-secondary hover:border-border-strong",
      )}
    >
      {tone && (
        <span className={cn("h-1.5 w-1.5 rounded-full", tone)} />
      )}
      {label}
      <span className={cn(
        "rounded-full px-1.5 text-[10px] tabular-nums",
        active ? "bg-text-inverse/15" : "bg-surface-tertiary",
      )}>{count}</span>
    </button>
  );
}

function WatchlistRow({ match, onAdvance, onDraft, onIcs, draftLoading, draftOpen, onCloseDraft }) {
  const status = match.application_status || "detected";
  const stateMeta = STATES.find((s) => s.id === status) ?? STATES[0];
  const next = NEXT[status];

  return (
    <Card className="p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="success" size="xs" leftIcon={<GraduationCap className="h-3 w-3" />}>
              {match.school_id}
            </Badge>
            {match.school_policy && (
              <Badge variant="neutral" size="xs">{match.school_policy}</Badge>
            )}
            {match.urgency_score >= 30 && (
              <Badge variant="warning" size="xs" leftIcon={<Flame className="h-3 w-3" />}>
                urg {Math.round(match.urgency_score)}
              </Badge>
            )}
            <Badge variant="info" size="xs">
              <span className={cn("mr-1 inline-block h-1.5 w-1.5 rounded-full", stateMeta.tone)} />
              {stateMeta.label}
            </Badge>
          </div>

          <a
            href={match.job_url}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-2 block text-[15px] font-semibold text-text-primary hover:text-ink"
          >
            {match.job_title_en || match.job_title}
          </a>
          <p className="mt-0.5 text-sm text-text-secondary">
            {match.job_company}
            {match.job_location && ` · ${match.job_location}`}
          </p>
        </div>

        <div className="text-right">
          <p className="text-2xl font-semibold tabular-nums text-text-primary">
            {Math.round(match.score_final)}
          </p>
          <p className="text-[11px] uppercase tracking-wider text-text-tertiary">score</p>
        </div>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border-light pt-3">
        {next && (
          <Button size="sm" variant="ghost" onClick={onAdvance}>
            <ChevronRight className="h-3.5 w-3.5" />
            {STATES.find((s) => s.id === next)?.label}
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          onClick={onDraft}
          disabled={draftLoading}
        >
          {draftLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FileText className="h-3.5 w-3.5" />}
          {match.has_draft ? "Regenerate letter" : "Generate draft"}
        </Button>
        <Button size="sm" variant="ghost" onClick={onIcs}>
          <Calendar className="h-3.5 w-3.5" />
          .ics
        </Button>
        <a
          href={match.job_url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-surface px-2 text-xs font-medium text-text-primary hover:border-border-strong"
        >
          <ExternalLink className="h-3.5 w-3.5" />
          Job posting
        </a>
      </div>

      {draftOpen && (
        <DraftDrawer jobHash={match.job_hash} onClose={onCloseDraft} />
      )}
    </Card>
  );
}

function DraftDrawer({ jobHash, onClose }) {
  const { data: draft, isLoading, isError, error } = useQuery({
    queryKey: ["draft", jobHash],
    queryFn: () => watchlistApi.getDraft(jobHash),
  });

  return (
    <div className="mt-3 rounded-lg border border-info-border bg-info-light/40 p-3">
      <div className="flex items-center justify-between text-xs">
        <span className="font-semibold text-info">
          <Mail className="mr-1 inline h-3.5 w-3.5" />
          Draft letter
        </span>
        <button
          type="button"
          onClick={onClose}
          className="text-text-tertiary hover:text-text-primary"
        >
          close
        </button>
      </div>
      {/* A-31: un fallo de carga dejaba el `<pre>` VACÍO (`draft || ""`), que
          es peor que un hueco: parece que el borrador se generó en blanco. No
          se usa `QueryState` aquí porque el contenedor ya tiene su propio marco
          y una tarjeta dentro de otra quedaría mal; lo que importa es el
          `role="alert"`, que es lo que lo hace audible. */}
      {isError ? (
        <p role="alert" className="mt-2 text-[12px] text-error">
          Could not load the draft
          {error?.message ? `: ${error.message}` : "."}
        </p>
      ) : (
        <pre className="mt-2 max-h-80 overflow-y-auto whitespace-pre-wrap break-words rounded bg-surface p-3 text-[12px] leading-relaxed text-text-primary">
          {isLoading ? "Loading..." : (draft || "")}
        </pre>
      )}
    </div>
  );
}
