import { useRef, useState } from "react";
import {
  FileText,
  CheckCircle2,
  Trash2,
  Upload,
  Save,
  Sparkles,
  AlertCircle,
} from "lucide-react";
import {
  useProfile,
  useUpdateProfile,
  useUploadCV,
  useDeleteCV,
} from "../hooks/useProfile";
import ChangePasswordForm from "../components/ChangePasswordForm";
import TagList from "../components/TagList";
import CvAnalysisBanner from "../components/CvAnalysisBanner";
import { useCvAnalysis } from "../hooks/useCvAnalysis";
import {
  Button,
  Input,
  Select,
  PageHeader,
  Card,
  cn,
} from "../components/ui";

const REMOTE_OPTIONS = [
  { value: "any", label: "Any" },
  { value: "remote_only", label: "Remote" },
  { value: "hybrid", label: "Hybrid" },
  { value: "onsite", label: "Onsite" },
];

function SectionCard({ title, description, children }) {
  return (
    <Card padding="lg" className="space-y-4">
      <header>
        <h2 className="text-base font-semibold tracking-tight text-text-primary">
          {title}
        </h2>
        {description && (
          <p className="mt-0.5 text-sm text-text-secondary">{description}</p>
        )}
      </header>
      {children}
    </Card>
  );
}

export default function ProfilePage() {
  const { data: profile, isLoading, error } = useProfile();
  const updateProfile = useUpdateProfile();
  const uploadCV = useUploadCV();
  const deleteCV = useDeleteCV();
  const cvAnalysis = useCvAnalysis();
  const fileInputRef = useRef(null);

  const [form, setForm] = useState(null);
  const [hydratedFor, setHydratedFor] = useState(null);

  // Hidratamos el formulario con la revisión que llega del servidor.
  // setState durante render (sin useEffect) es el patrón recomendado para
  // derivar estado de props/queries — evita el flash y la regla del lint.
  // Sólo re-hidrata si `updated_at` CAMBIÓ, así que un refetch por foco de
  // ventana no se lleva por delante lo que el usuario esté escribiendo.
  // DT-148 A5: la hidratación era ÚNICA (`profile && !form`). Cuando el
  // análisis del CV terminaba, el hook invalidaba ["profile"] y el servidor ya
  // traía título y skills autocompletados, pero el formulario conservaba los
  // valores viejos — y «Save» los volvía a escribir encima. Se re-hidrata
  // cuando cambia la revisión del perfil.
  if (profile && hydratedFor !== profile.updated_at) {
    setHydratedFor(profile.updated_at);
    setForm({
      title: profile.title || "",
      skills: profile.skills || [],
      locations: profile.locations || [],
      salary_min: profile.salary_min ?? "",
      salary_max: profile.salary_max ?? "",
      remote_pref: profile.remote_pref || "any",
      watchlist_schools_enabled: profile.watchlist_schools_enabled ?? false,
    });
  }

  // El ORDEN importa (DT-148 A5): con `isLoading || !form` delante, un error
  // de carga dejaba `form` sin hidratar para siempre y la rama de error era
  // INALCANZABLE — spinner infinito. `useProfile` no reintenta (retry: false).
  if (isLoading) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-border border-t-ink" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="mx-auto max-w-3xl p-6">
        <div className="rounded-xl border border-error-border bg-error-light p-4 text-sm text-error">
          Error loading profile: {error.message}
        </div>
      </div>
    );
  }

  if (!form) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-border border-t-ink" />
      </div>
    );
  }

  function setField(field, value) {
    setForm((prev) => ({ ...prev, [field]: value }));
  }

  function handleSave() {
    updateProfile.mutate({
      title: form.title || null,
      skills: form.skills,
      locations: form.locations,
      salary_min: form.salary_min ? Number(form.salary_min) : null,
      salary_max: form.salary_max ? Number(form.salary_max) : null,
      remote_pref: form.remote_pref,
      watchlist_schools_enabled: form.watchlist_schools_enabled,
    });
  }

  function handleUploadCV(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    // Al subir, arranca la barra de progreso del autocompletado (SSE) y se
    // mezclan las skills que la extracción ya devuelve, como en el onboarding
    // (DT-148 A5: aquí se perdían hasta la siguiente recarga).
    uploadCV.mutate(file, {
      onSuccess: (result) => {
        if (result?.skills_extracted?.length) {
          setForm((prev) => ({
            ...prev,
            skills: [...new Set([...prev.skills, ...result.skills_extracted])],
          }));
        }
        cvAnalysis.start();
      },
    });
  }

  return (
    <div className="mx-auto max-w-3xl px-4 py-6 sm:px-6 sm:py-8">
      <PageHeader
        eyebrow="Account"
        title="Profile"
        description="Manage how SwissJob understands what you're looking for."
      />

      <div className="mt-6 space-y-5">
        {/* Identity */}
        <SectionCard
          title="Role & identity"
          description="The headline role you're targeting. Used as context for the AI ranking."
        >
          <Input
            label="Job title / role"
            value={form.title}
            onChange={(e) => setField("title", e.target.value)}
            placeholder="e.g. Senior Backend Engineer, AI Evaluator"
          />
        </SectionCard>

        {/* CV */}
        <SectionCard
          title="CV / Resume"
          description="Upload your CV — we extract skills and create a semantic embedding for matching."
        >
          {profile.cv_text ? (
            <div className="flex items-start gap-3 rounded-lg border border-success-border bg-success-light p-3">
              <CheckCircle2 className="h-5 w-5 shrink-0 text-success" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium text-text-primary">
                  CV uploaded
                </p>
                <p className="text-xs text-text-secondary">
                  {profile.cv_text.length.toLocaleString()} characters
                  {profile.has_cv_embedding && " · Embedding generated"}
                </p>
              </div>
              <Button
                variant="ghost"
                size="sm"
                leftIcon={<Trash2 className="h-3.5 w-3.5" />}
                loading={deleteCV.isPending}
                onClick={() => deleteCV.mutate()}
                className="text-error hover:bg-error-light"
              >
                Delete
              </Button>
            </div>
          ) : (
            <div className="flex items-start gap-3 rounded-lg border border-dashed border-border bg-surface-secondary p-3">
              <FileText className="h-5 w-5 shrink-0 text-text-tertiary" aria-hidden="true" />
              <p className="text-sm text-text-secondary">No CV uploaded yet.</p>
            </div>
          )}

          <input
            ref={fileInputRef}
            type="file"
            accept=".pdf,.docx"
            onChange={handleUploadCV}
            className="hidden"
          />
          <Button
            variant="primary"
            leftIcon={<Upload className="h-4 w-4" />}
            loading={uploadCV.isPending}
            onClick={() => fileInputRef.current?.click()}
          >
            {profile.cv_text ? "Replace CV (PDF / DOCX)" : "Upload CV (PDF / DOCX)"}
          </Button>

          <CvAnalysisBanner
            active={cvAnalysis.active}
            stage={cvAnalysis.stage}
            percent={cvAnalysis.percent}
            message={cvAnalysis.message}
            onDismiss={cvAnalysis.dismiss}
          />
          {uploadCV.isError && (
            <p className="flex items-center gap-1.5 text-sm text-error">
              <AlertCircle className="h-4 w-4" />
              {uploadCV.error.message}
            </p>
          )}
        </SectionCard>

        {/* Skills */}
        <SectionCard
          title="Skills, languages & certifications"
          description="Add anything that should weigh in your match score."
        >
          <TagList
            items={form.skills}
            onChange={(next) => setField("skills", next)}
            placeholder="Add skill, language, tool, certification..."
            variant="brand"
            emptyText="No skills yet — they boost your matching accuracy."
            inputAriaLabel="Add skill"
          />
        </SectionCard>

        {/* Locations & remote */}
        <SectionCard
          title="Preferences"
          description="Where you want to work and your salary expectations."
        >
          <div className="space-y-2">
            <span className="block text-sm font-medium text-text-primary">
              Preferred locations
            </span>
            <TagList
              items={form.locations}
              onChange={(next) => setField("locations", next)}
              placeholder="e.g. Zurich, Lausanne"
              emptyText="No preferred locations yet."
            />
          </div>

          <Select
            label="Remote preference"
            value={form.remote_pref}
            onChange={(e) => setField("remote_pref", e.target.value)}
          >
            {REMOTE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </Select>

          <div>
            <span className="mb-1.5 block text-sm font-medium text-text-primary">
              Salary range (CHF / year)
            </span>
            <div className="grid grid-cols-2 gap-3">
              <Input
                type="number"
                inputMode="numeric"
                placeholder="Min"
                value={form.salary_min}
                onChange={(e) => setField("salary_min", e.target.value)}
              />
              <Input
                type="number"
                inputMode="numeric"
                placeholder="Max"
                value={form.salary_max}
                onChange={(e) => setField("salary_max", e.target.value)}
              />
            </div>
          </div>

          <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-border bg-surface-secondary p-3">
            <input
              type="checkbox"
              className="mt-0.5 h-4 w-4 rounded border-border-strong text-ink-900 focus:ring-ink-900"
              checked={form.watchlist_schools_enabled}
              onChange={(e) =>
                setField("watchlist_schools_enabled", e.target.checked)
              }
            />
            <span className="text-sm">
              <span className="block font-medium text-text-primary">
                Vigilancia de colegios suizos
              </span>
              <span className="block text-text-secondary">
                Activa el seguimiento de una lista cerrada de 17 colegios
                internacionales y desactiva la penalización del sector docencia
                solo para esos colegios.
              </span>
            </span>
          </label>
        </SectionCard>

        <SectionCard
          title="Password"
          description="Changing it signs you out everywhere, including here."
        >
          <ChangePasswordForm />
        </SectionCard>
      </div>

      {/* Sticky save bar */}
      <div className="sticky bottom-20 mt-6 lg:bottom-4">
        <div
          className={cn(
            "flex items-center justify-between gap-3 rounded-xl border border-border bg-surface/95 backdrop-blur-lg p-3 shadow-card-hover",
          )}
        >
          <div className="flex items-center gap-2 text-sm text-text-secondary">
            <Sparkles className="h-4 w-4 text-text-tertiary" aria-hidden="true" />
            <span>
              Changes apply to new analyses.{" "}
              {updateProfile.isSuccess && (
                <span className="text-success">Saved.</span>
              )}
              {updateProfile.isError && (
                <span className="text-error">
                  {updateProfile.error.message}
                </span>
              )}
            </span>
          </div>
          <Button
            variant="primary"
            leftIcon={<Save className="h-4 w-4" />}
            loading={updateProfile.isPending}
            onClick={handleSave}
          >
            Save profile
          </Button>
        </div>
      </div>
    </div>
  );
}
