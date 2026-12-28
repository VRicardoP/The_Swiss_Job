import useAuthStore from "../stores/authStore";

const BASE = "/api/v1";

/**
 * A-26 — toda petición tiene techo. Antes NINGUNA lo tenía.
 *
 * `grep -rn "AbortController|signal|timeout" frontend/src/` no devolvía nada, así
 * que una petición colgada dejaba el spinner girando indefinidamente y no había
 * forma de cortarla. Y no es teórico: los techos del servidor son muy altos —
 * gunicorn mata al worker a los **420 s** y nginx espera hasta **3600 s**
 * (`proxy_read_timeout`)—, de modo que un upstream que no contesta tiene al
 * usuario mirando una rueda hasta una hora.
 *
 * El valor se eligió con las dos cotas medidas, no a ojo:
 *
 *   - el camino legítimo MÁS LENTO que el proyecto ha medido es el recorrido
 *     completo del feed en frío: **47,5 s** (CLAUDE.md, «Rendimiento del feed
 *     servido»). Un timeout por debajo de eso rompería la rama de respaldo del
 *     `limit=3000`, que es justo lo que no se puede romper.
 *   - el techo de nginx son 3600 s, que es lo que hay que dejar de esperar.
 *
 * 120 s es 2,5× el peor camino conocido y 1/30 del techo del proxy: convierte
 * una hora de rueda en un error que la interfaz puede pintar, sin tocar ningún
 * recorrido real. Se puede subir por llamada con `timeoutMs` donde haga falta.
 */
const TIMEOUT_POR_DEFECTO_MS = 120_000;

export const TECHO_POR_DEFECTO_MS = TIMEOUT_POR_DEFECTO_MS;

// Exportada para poder probarla: casi ningún método del API expone sus
// `options`, así que desde fuera no hay forma de forzar un plazo corto. Es el
// mismo motivo por el que `cerrarSesion` y `manejarCambioDeAlmacen` viven
// fuera de su hook.
export function conTecho(init = {}, timeoutMs = TIMEOUT_POR_DEFECTO_MS) {
  // Si el llamador ya trae su propio `signal` se respetan los DOS: el suyo para
  // cancelar y el del reloj para no esperar indefinidamente. `AbortSignal.any`
  // no está en todos los navegadores que este bundle soporta, así que se
  // comprueba antes en vez de darlo por hecho.
  const reloj = AbortSignal.timeout(timeoutMs);
  if (!init.signal) return { ...init, signal: reloj };
  if (typeof AbortSignal.any === "function") {
    return { ...init, signal: AbortSignal.any([init.signal, reloj]) };
  }
  // R-29: sin `any` se combinan a mano; devolver `init` tal cual dejaba la
  // petición sin techo.
  const ambos = new AbortController();
  for (const signal of [init.signal, reloj]) {
    if (signal.aborted) ambos.abort(signal.reason);
    else signal.addEventListener("abort", () => ambos.abort(signal.reason), { once: true });
  }
  return { ...init, signal: ambos.signal };
}

// C6: los únicos estados que significan «esta credencial ya no vale». Un 500,
// un 502 o un corte de red NO terminan la sesión: antes, cualquier error la
// cerraba y un fallo transitorio echaba al usuario.
const ESTADOS_QUE_CIERRAN_SESION = new Set([401, 403]);

export function endsSession(status) {
  return ESTADOS_QUE_CIERRAN_SESION.has(status);
}

function getAuthHeaders() {
  // El store es la única fuente: él lo persiste en localStorage y lo rehidrata
  // al arrancar. Leer aquí localStorage por separado era una segunda copia que
  // se quedaba atrás justo después de renovar el token.
  const token = useAuthStore.getState().token;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

// Promesa compartida: N peticiones en vuelo que reciben 401 provocan UN refresh,
// no N. Se limpia al terminar para que el siguiente 401 pueda reintentarlo.
let refreshing = null;

function refreshSession() {
  if (!refreshing) {
    refreshing = (async () => {
      // A-12: releer el almacén ANTES de canjear. El listener de `storage`
      // rehidrata lo que rotó otra pestaña, pero el evento es asíncrono y hay
      // una ventana en la que la memoria sigue rancia; aquí se cierra. Presentar
      // un token ya canjeado es lo que el servidor lee como robo.
      useAuthStore.getState().sincronizarDesdeAlmacen();
      const rt = useAuthStore.getState().refreshToken;
      if (!rt) {
        const err = new Error("sin refresh token");
        err.sessionEnded = true;
        throw err;
      }
      try {
        const data = await authApi.refresh(rt);
        const store = useAuthStore.getState();
        store.setAuth(
          data.access_token,
          data.refresh_token,
          data.user ?? store.user,
        );
        return data;
      } catch (err) {
        // Sólo un 401/403 del propio refresh prueba que la credencial murió.
        // Si el refresh falla por red o por un 500, la sesión sigue viva.
        if (endsSession(err.status)) err.sessionEnded = true;
        throw err;
      }
    })().finally(() => {
      refreshing = null;
    });
  }
  return refreshing;
}

// Renueva y dice si se puede reintentar. Cierra sesión SOLO si el refresh
// demostró que la credencial ya no sirve.
async function renovarSesion() {
  try {
    await refreshSession();
    return true;
  } catch (err) {
    if (err.sessionEnded) {
      // A-28: el propio `logout` del store vacía la caché de la cuenta que sale.
      useAuthStore.getState().logout();
    }
    return false;
  }
}

// `fetch` autenticado en crudo, para las tres rutas que necesitan la Response
// entera (multipart, blob): sin esto, la sesión se caía a los 30 min justo en
// una subida de CV o una descarga de .ics.
async function authFetch(url, init = {}, _reintentado = false) {
  const { timeoutMs, ...resto } = init;
  const res = await fetch(
    url,
    conTecho(
      { ...resto, headers: { ...getAuthHeaders(), ...resto.headers } },
      timeoutMs,
    ),
  );
  if (res.status !== 401 || _reintentado) return res;
  if (!(await renovarSesion())) return res;
  return authFetch(url, init, true);
}

async function request(path, options = {}) {
  const { headers: optHeaders, raw, timeoutMs, ...rest } = options;
  const res = await fetch(
    `${BASE}${path}`,
    conTecho(
      {
        ...rest,
        headers: { "Content-Type": "application/json", ...optHeaders },
      },
      timeoutMs,
    ),
  );
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = body.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((e) => e.msg || JSON.stringify(e)).join("; ")
          : detail
            ? JSON.stringify(detail)
            : res.statusText;
    const err = new Error(message);
    err.status = res.status;
    throw err;
  }
  if (res.status === 204) return undefined;
  return raw ? res.text() : res.json();
}

async function authRequest(path, options = {}) {
  const { _reintentado, ...rest } = options;
  try {
    return await request(path, {
      ...rest,
      headers: { ...getAuthHeaders(), ...rest.headers },
    });
  } catch (err) {
    if (err.status !== 401 || _reintentado) throw err;
    if (!(await renovarSesion())) throw err;
    // El reintento vuelve a leer la cabecera, que ya lleva el token nuevo.
    return authRequest(path, { ...rest, _reintentado: true });
  }
}

export const jobsApi = {
  search(params = {}) {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== null && v !== undefined && v !== "" && v !== false) {
        qs.set(k, v);
      }
    }
    const query = qs.toString();
    return authRequest(`/jobs/search${query ? `?${query}` : ""}`);
  },

  getJob(hash) {
    return authRequest(`/jobs/${hash}`);
  },

};

export const profileApi = {
  getProfile() {
    return authRequest("/profile");
  },

  updateProfile(data) {
    return authRequest("/profile", {
      method: "PUT",
      body: JSON.stringify(data),
    });
  },

  async uploadCV(file) {
    const formData = new FormData();
    formData.append("file", file);
    // authFetch y no authRequest: el boundary del multipart lo pone el
    // navegador, así que aquí NO se fija Content-Type.
    const res = await authFetch(`${BASE}/profile/cv`, {
      method: "POST",
      body: formData,
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      const err = new Error(body.detail || res.statusText);
      err.status = res.status;
      throw err;
    }
    return res.json();
  },

  deleteCV() {
    return authRequest("/profile/cv", { method: "DELETE" });
  },
};

export const authApi = {
  // Público: dice si el servidor admite altas.
  registration() {
    return request("/auth/registration");
  },

  // Responde 204 y corta TODAS las sesiones, ésta incluida.
  changePassword(current_password, new_password) {
    return authRequest("/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password, new_password }),
    });
  },

  register(email, password, gdpr_consent) {
    return request("/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password, gdpr_consent }),
    });
  },

  login(email, password) {
    return request("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
  },

  refresh(refresh_token) {
    return request("/auth/refresh", {
      method: "POST",
      body: JSON.stringify({ refresh_token }),
    });
  },

  // A-11: este método FALTABA, y por eso toda la maquinaria de sesiones
  // revocables de T9 estaba muerta — el endpoint existe y está probado desde
  // septiembre, pero ningún cliente lo llamaba. No exige access token a
  // propósito (cerrar sesión tiene que funcionar justo cuando el access ya
  // caducó) y devuelve 204 siempre, que `request` ya trata como sin cuerpo.
  logout(refresh_token) {
    return request("/auth/logout", {
      method: "POST",
      body: JSON.stringify({ refresh_token }),
    });
  },

  getMe() {
    return authRequest("/auth/me");
  },
};

export const searchesApi = {
  list(params = {}) {
    const qs = new URLSearchParams();
    if (params.limit) qs.set("limit", params.limit);
    if (params.offset !== undefined) qs.set("offset", params.offset);
    const query = qs.toString();
    return authRequest(`/searches${query ? `?${query}` : ""}`);
  },

  create(data) {
    return authRequest("/searches", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  update(id, data) {
    return authRequest(`/searches/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    });
  },

  remove(id) {
    return authRequest(`/searches/${id}`, { method: "DELETE" });
  },

  run(id) {
    return authRequest(`/searches/${id}/run`, { method: "POST" });
  },
};

export const notificationsApi = {
  // H13/T10: vale de un solo uso para el SSE. `EventSource` no manda
  // cabeceras, así que antes el JWT iba en la query string y acababa en los
  // logs de acceso; el vale caduca en 30 s y se canjea una sola vez.
  streamTicket() {
    return authRequest("/notifications/stream-ticket", { method: "POST" });
  },

  list(params = {}) {
    const qs = new URLSearchParams();
    if (params.limit) qs.set("limit", params.limit);
    if (params.offset !== undefined) qs.set("offset", params.offset);
    const query = qs.toString();
    return authRequest(`/notifications${query ? `?${query}` : ""}`);
  },

  markRead(id) {
    return authRequest(`/notifications/${id}/read`, { method: "PUT" });
  },
};

export const documentsApi = {
  async generateAndFetch(jobHash, docType, language, operationId) {
    const result = await documentsApi.generate(jobHash, docType, language, operationId);
    if (result.status !== "delivered") return result;
    try {
      return await documentsApi.get(result.document_id);
    } catch (error) {
      // A receipt remains valid after deletion. Close this operation without
      // silently generating another document; other errors remain retryable.
      if (error.status === 404) return { ...result, status: "removed" };
      throw error;
    }
  },

  pending() {
    return authRequest("/documents/operations");
  },

  retry(operationId) {
    return authRequest(`/documents/operations/${operationId}/retry`, { method: "POST" });
  },
  get(documentId) {
    return authRequest(`/documents/item/${documentId}`);
  },

  page(cursor = null) {
    return authRequest(`/documents${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""}`);
  },
  generate(jobHash, docType, language = "en", operationId = null) {
    return authRequest("/documents/generate", {
      method: "POST",
      body: JSON.stringify({
        job_hash: jobHash,
        operation_id: operationId,
        doc_type: docType,
        language,
      }),
    });
  },

  listForJob(jobHash, docType = null) {
    const qs = new URLSearchParams();
    if (docType) qs.set("doc_type", docType);
    const query = qs.toString();
    return authRequest(`/documents/${jobHash}${query ? `?${query}` : ""}`);
  },

  remove(documentId) {
    return authRequest(`/documents/${documentId}`, { method: "DELETE" });
  },
};

export const analyticsApi = {
  analyze(params = {}) {
    return authRequest('/analytics/analyze', {
      method: 'POST',
      body: JSON.stringify({ min_rejected: params.min_rejected ?? 2 }),
    })
  },

  listSuggestions(statusFilter = 'pending') {
    return authRequest(`/analytics/suggestions?status_filter=${statusFilter}`)
  },

  reviewSuggestion(id, action) {
    return authRequest(`/analytics/suggestions/${id}/review`, {
      method: 'POST',
      body: JSON.stringify({ action }),
    })
  },

  listFilters() {
    return authRequest('/analytics/filters')
  },

  createFilter(data) {
    return authRequest('/analytics/filters', {
      method: 'POST',
      body: JSON.stringify(data),
    })
  },

  async deleteFilter(id) {
    const res = await authFetch(`${BASE}/analytics/filters/${id}`, {
      method: 'DELETE',
    })
    if (!res.ok) {
      const body = await res.json().catch(() => ({}))
      const err = new Error(body.detail || res.statusText)
      err.status = res.status
      throw err
    }
    // 204 No Content — sin body
  },
}

export const matchApi = {
  getFacets(params = {}) {
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    const query = qs.toString();
    return authRequest(`/match/facets${query ? `?${query}` : ""}`);
  },

  getResults(params = {}) {
    const qs = new URLSearchParams();
    if (params.limit) qs.set("limit", params.limit);
    if (params.offset !== undefined) qs.set("offset", params.offset);
    if (params.category) qs.set("category", params.category);
    if (params.q) qs.set("q", params.q);
    if (params.translate === false) qs.set("translate", "false");
    const query = qs.toString();
    return authRequest(`/match/results${query ? `?${query}` : ""}`);
  },

  // #102-#104: descarte en lote (y recuperación) y papelera de 24 h.
  setDismissals(jobHashes, action) {
    return authRequest("/match/dismissals", {
      method: "POST",
      body: JSON.stringify({ job_hashes: jobHashes, action }),
    });
  },

  // Traducción de títulos A PETICIÓN: lo único que gasta cuota de Groq.
  translateTitles(jobHashes) {
    return authRequest("/match/title-translations", {
      method: "POST",
      body: JSON.stringify({ job_hashes: jobHashes }),
    });
  },

  getDismissed() {
    return authRequest("/match/dismissals");
  },

  submitFeedback(jobHash, feedback) {
    return authRequest(`/match/${jobHash}/feedback`, {
      method: "POST",
      body: JSON.stringify({ feedback }),
    });
  },

  submitImplicit(jobHash, action, durationMs = null) {
    const body = { action };
    if (durationMs !== null) body.duration_ms = durationMs;
    return authRequest(`/match/${jobHash}/implicit`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  clearFeedback(jobHash) {
    return authRequest(`/match/${jobHash}/feedback`, { method: "DELETE" });
  },

  getSaved(params = {}) {
    const qs = new URLSearchParams();
    if (params.limit) qs.set("limit", params.limit);
    if (params.offset !== undefined) qs.set("offset", params.offset);
    if (params.translate === false) qs.set("translate", "false");
    const query = qs.toString();
    return authRequest(`/match/saved${query ? `?${query}` : ""}`);
  },
};

// #106-#107: filtros de admisión COMPARTIDOS — retiran ofertas para todos
// los perfiles, distintos de los filtros de exclusión de cada uno.
export const admissionFiltersApi = {
  list() {
    return authRequest("/admission-filters");
  },

  preview(pattern) {
    return authRequest("/admission-filters/preview", {
      method: "POST",
      body: JSON.stringify({ pattern }),
    });
  },

  declare(patterns) {
    return authRequest("/admission-filters", {
      method: "PUT",
      body: JSON.stringify({ patterns }),
    });
  },
};

// Watchlist API — colegios suizos vigilados
export const watchlistApi = {
  setStatus(jobHash, applicationStatus) {
    return authRequest(`/watchlist/match/${jobHash}/status`, {
      method: "POST",
      body: JSON.stringify({ application_status: applicationStatus }),
    });
  },
  generateDraft(jobHash, templateOverride = null) {
    return authRequest(`/watchlist/match/${jobHash}/draft`, {
      method: "POST",
      body: JSON.stringify(
        templateOverride ? { template_override: templateOverride } : {},
      ),
    });
  },
  // Devuelve el borrador guardado como texto plano (no JSON)
  getDraft(jobHash) {
    return authRequest(`/watchlist/match/${jobHash}/draft`, {
      raw: true, // text/plain, no JSON.parse
    });
  },
  // Descarga el .ics como Blob respetando los headers de auth + manejo
  // de errores estándar. Reemplaza al fetch() directo que existía en
  // WatchlistPage y evitaba el wrapper de auth.
  async downloadIcs(jobHash) {
    const res = await authFetch(
      `${BASE}/watchlist/match/${jobHash}/calendar.ics`,
    );
    if (!res.ok) {
      const err = new Error(`HTTP ${res.status}: ${res.statusText}`);
      err.status = res.status;
      throw err;
    }
    return res.blob();
  },
};
