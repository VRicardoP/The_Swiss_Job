import { memo } from "react";
import { Link } from "react-router-dom";
import {
  ThumbsUp,
  ThumbsDown,
  ArrowUpRight,
  ExternalLink,
  Languages,
  Check,
  MapPin,
  Building2,
  Sparkles,
  GraduationCap,
  Flame,
} from "lucide-react";
import { Avatar, Badge, cn } from "./ui";

function formatSalary(min, max) {
  if (!min && !max) return null;
  const fmt = (v) => (v >= 1000 ? `${Math.round(v / 1000)}k` : v);
  if (min && max) return `${fmt(min)}–${fmt(max)} CHF`;
  if (min) return `from ${fmt(min)} CHF`;
  return `up to ${fmt(max)} CHF`;
}

function toneForScore(value) {
  if (value >= 70) return { ring: "stroke-success", text: "text-success", track: "stroke-success/15" };
  if (value >= 40) return { ring: "stroke-warning", text: "text-warning", track: "stroke-warning/15" };
  return { ring: "stroke-error", text: "text-error", track: "stroke-error/15" };
}

function ScoreRing({ value, size = 56 }) {
  const v = Math.max(0, Math.min(100, Math.round(value)));
  const stroke = 5;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const offset = c * (1 - v / 100);
  const tone = toneForScore(v);
  return (
    <div
      className="relative shrink-0"
      style={{ width: size, height: size }}
      aria-label={`Match score ${v} out of 100`}
    >
      <svg width={size} height={size} className="-rotate-90">
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          strokeWidth={stroke}
          className={cn("stroke-ink/10", tone.track)}
        />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={c}
          strokeDashoffset={offset}
          className={cn("transition-all duration-500 ease-out", tone.ring)}
        />
      </svg>
      <div className="absolute inset-0 flex items-center justify-center">
        <span className={cn("text-base font-semibold tracking-tight tabular-nums", tone.text)}>
          {v}
        </span>
      </div>
    </div>
  );
}

function FeedbackButton({ active, activeTone = "success", icon, label, onClick, title }) {
  const tones = {
    success: "bg-success-light text-success ring-1 ring-success-border",
    error:   "bg-error-light text-error ring-1 ring-error-border",
  };
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-pressed={active}
      className={cn(
        "inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-xs font-medium transition-all duration-150",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ink focus-visible:ring-offset-1",
        active
          ? tones[activeTone]
          : "bg-surface text-text-secondary border border-border hover:border-border-strong hover:text-text-primary",
      )}
    >
      {icon}
      {label}
    </button>
  );
}

function MatchCard({
  match,
  onFeedback,
  onClearFeedback,
  onImplicit,
  onDismiss,
  selected,
  onToggleSelect,
}) {
  const salary = formatSalary(match.job_salary_min, match.job_salary_max);

  function handleJobClick() {
    onImplicit?.({ jobHash: match.job_hash, action: "opened" });
  }

  function toggleFeedback(kind) {
    if (match.feedback === kind) {
      onClearFeedback?.({ jobHash: match.job_hash });
    } else {
      onFeedback?.({ jobHash: match.job_hash, feedback: kind });
    }
  }

  const title = match.job_title_en || match.job_title;

  return (
    <article
      className={cn(
        "group rounded-xl border bg-surface p-4 sm:p-5 transition-all duration-150 hover:border-border-strong hover:shadow-card-hover",
        selected ? "border-ink" : "border-border",
      )}
    >
      <div className="flex gap-3 sm:gap-4">
        {onToggleSelect && (
          <input
            type="checkbox"
            checked={Boolean(selected)}
            onChange={() => onToggleSelect(match.job_hash)}
            aria-label={`Select ${title}`}
            className="mt-3 h-4 w-4 shrink-0 accent-ink"
          />
        )}
        <Avatar name={match.job_company || "?"} size="md" />

        <div className="min-w-0 flex-1">
          {/* Encabezado */}
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 flex-1">
              <Link
                to={`/job/${match.job_hash}`}
                onClick={handleJobClick}
                className="block truncate text-[15px] font-semibold tracking-tight text-text-primary hover:text-ink"
                title={match.job_title_en ? match.job_title : undefined}
              >
                {title}
              </Link>
              {/* H12/T7: hacía falta también el idioma. Con `job_language`
                  nulo o vacío —que es el 96,9 % del feed mientras el almacén
                  derivado no lo resuelve— se leía «Translated from » a secas,
                  una frase a medias. */}
              {match.job_title_en && match.job_language && (
                <span className="mt-0.5 inline-flex items-center gap-1 text-[10px] text-text-quaternary">
                  <Languages className="h-3 w-3" aria-hidden="true" />
                  Translated from {match.job_language?.toUpperCase()}
                </span>
              )}
              <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-sm text-text-secondary">
                {match.job_company && (
                  <span className="inline-flex items-center gap-1 truncate">
                    <Building2 className="h-3.5 w-3.5 text-text-quaternary" aria-hidden="true" />
                    <span className="truncate">{match.job_company}</span>
                  </span>
                )}
                {match.job_location && (
                  <span className="inline-flex items-center gap-1">
                    <MapPin className="h-3.5 w-3.5 text-text-quaternary" aria-hidden="true" />
                    {match.job_location}
                  </span>
                )}
              </p>
            </div>

            <ScoreRing value={match.score_final} />
          </div>

          {/* Meta: source + watchlist + urgency + salary */}
          <div className="mt-2 flex flex-wrap items-center gap-2">
            {match.school_id && (
              <Badge
                variant="success"
                size="xs"
                leftIcon={<GraduationCap className="h-3 w-3" />}
                title={`Watchlist • ${match.school_policy ?? ""}`}
              >
                Watchlist
              </Badge>
            )}
            {match.urgency_score >= 30 && (
              <Badge
                variant="warning"
                size="xs"
                leftIcon={<Flame className="h-3 w-3" />}
                title="Urgency score"
              >
                urg {Math.round(match.urgency_score)}
              </Badge>
            )}
            {match.application_status && match.application_status !== "detected" && (
              <Badge variant="info" size="xs" title="Estado candidatura">
                {match.application_status}
              </Badge>
            )}
            {match.job_source && (
              <Badge variant="neutral" size="xs">
                {match.job_source}
              </Badge>
            )}
            {salary && (
              <span className="ml-auto text-sm font-semibold tabular-nums text-text-primary">
                {salary}
              </span>
            )}
          </div>
        </div>
      </div>

      {/* Descripción del puesto */}
      {match.job_description && (
        <p className="mt-3 line-clamp-3 text-sm leading-relaxed text-text-secondary">
          {match.job_description}
        </p>
      )}

      {/* Skills matching / missing */}
      {(match.matching_skills.length > 0 || match.missing_skills.length > 0) && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {/* G8/P2-3: las dos listas son hermanas del MISMO div, así que la
              clave tiene que llevar la lista de la que sale. Cuando la misma
              skill aparecía en las dos, React veía `key` duplicada entre
              hermanos. El backend ya no puede producir ese solape, pero la
              clave es del render y no debe depender de esa garantía. */}
          {match.matching_skills.map((skill) => (
            <Badge key={`ok:${skill}`} variant="success" size="xs" leftIcon={<Check className="h-3 w-3" />}>
              {skill}
            </Badge>
          ))}
          {match.missing_skills.map((skill) => (
            <Badge key={`falta:${skill}`} variant="neutral" size="xs" className="line-through opacity-60">
              {skill}
            </Badge>
          ))}
        </div>
      )}

      {/* Explicación LLM */}
      {match.explanation && (
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-info-border bg-info-light/60 p-3">
          <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-info" aria-hidden="true" />
          <p className="text-xs leading-relaxed text-info">{match.explanation}</p>
        </div>
      )}

      {/* Acciones */}
      <div className="mt-4 flex items-center gap-2 border-t border-border-light pt-3">
        <FeedbackButton
          active={match.feedback === "thumbs_up"}
          activeTone="success"
          icon={<ThumbsUp className="h-3.5 w-3.5" />}
          label="Good"
          onClick={() => toggleFeedback("thumbs_up")}
          title={match.feedback === "thumbs_up" ? "Unmark" : "Save match"}
        />
        <FeedbackButton
          active={match.feedback === "thumbs_down"}
          activeTone="error"
          icon={<ThumbsDown className="h-3.5 w-3.5" />}
          label="Not for me"
          // #102: con `onDismiss` descarta de verdad (recuperable 24 h desde la
          // papelera); sin él, conserva el pulgar abajo de siempre.
          onClick={() =>
            onDismiss
              ? onDismiss(match.job_hash)
              : toggleFeedback("thumbs_down")
          }
          title={
            onDismiss
              ? "Dismiss (recoverable for 24 h)"
              : match.feedback === "thumbs_down"
                ? "Unmark"
                : "Dismiss"
          }
        />

        {match.job_url && (
          <a
            href={match.job_url}
            target="_blank"
            rel="noopener noreferrer"
            // A20-19: el clic abre el portal, no prueba que se haya aplicado.
            // `applied` es la señal de más peso (+1.0) y quedaba registrada
            // por un clic curioso; `opened` es lo que de verdad se sabe.
            onClick={() => onImplicit?.({ jobHash: match.job_hash, action: "opened" })}
            className={cn(
              "ml-auto inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-xs font-semibold",
              "bg-swiss-red text-white transition-colors duration-150",
              "hover:bg-swiss-red-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-swiss-red focus-visible:ring-offset-1",
            )}
          >
            Apply
            <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
          </a>
        )}
        <Link
          to={`/job/${match.job_hash}`}
          onClick={handleJobClick}
          className={cn(
            "inline-flex items-center gap-1 text-sm font-medium text-text-primary hover:text-ink",
            !match.job_url && "ml-auto",
          )}
        >
          View details
          <ArrowUpRight className="h-4 w-4" aria-hidden="true" />
        </Link>
      </div>
    </article>
  );
}

export default memo(MatchCard);
