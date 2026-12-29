// @vitest-environment jsdom
/** Registro apagable desde el servidor y cambio de contraseña. */
import { act } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { buttonByText, click, render, waitFor } from "../test/dom";

const api = vi.hoisted(() => ({ registration: vi.fn(), changePassword: vi.fn() }));
vi.mock("../components/NotificationBell", () => ({ default: () => null }));
vi.mock("../config/api", () => ({ authApi: api, endsSession: () => false }));

const { default: LoginPage } = await import("./LoginPage");
const { default: RegisterPage } = await import("./RegisterPage");
const { default: Navbar } = await import("../components/Navbar");
const { default: ChangePasswordForm } = await import("../components/ChangePasswordForm");
const { default: useAuthStore } = await import("../stores/authStore");

let view;
beforeEach(() => {
  vi.clearAllMocks();
  useAuthStore.getState().logout();
});
afterEach(() => view?.unmount());

async function mount(path) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Navbar />
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/register" element={<RegisterPage />} />
          <Route path="/profile" element={<ChangePasswordForm />} />
          <Route path="/elsewhere" element={<p>elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  // Deja resolver la consulta del registro.
  await act(() => new Promise((resolve) => setTimeout(resolve, 30)));
}
const text = () => view.container.textContent;

describe("registro", () => {
  it("abierto: hay enlace y la ruta sirve el formulario", async () => {
    api.registration.mockResolvedValue({ enabled: true });
    await mount("/login");
    expect(view.container.querySelector('a[href="/register"]')).not.toBeNull();
    await view.unmount();

    await mount("/register");
    expect(text()).toContain("Create your account");
  });

  it.each([
    ["apagado", () => Promise.resolve({ enabled: false })],
    ["la consulta falla", () => Promise.reject(new Error("offline"))],
  ])("%s: sin enlaces, y la ruta directa lleva al login", async (_name, reply) => {
    api.registration.mockImplementation(reply);
    await mount("/login");
    expect(view.container.querySelector('a[href="/register"]')).toBeNull();
    await view.unmount();

    await mount("/elsewhere");
    expect(text()).toContain("elsewhere");
    expect(text()).not.toContain("Get started");
    await view.unmount();

    await mount("/register");
    await waitFor(() => text().includes("Sign in to SwissJob"));
    expect(text()).not.toContain("Create your account");
  });
});

describe("cambio de contraseña", () => {
  async function fill(current, next, repeat) {
    const values = [current, next, repeat];
    const inputs = [...view.container.querySelectorAll('input[type="password"]')];
    await act(async () => {
      inputs.forEach((input, i) => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(
          input,
          values[i],
        );
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
    });
  }
  const submit = () => buttonByText(view.container, "Change password");

  beforeEach(async () => {
    useAuthStore.getState().setAuth("tok", "rt", { email: "a@example.com" });
    api.registration.mockResolvedValue({ enabled: false });
    await mount("/profile");
  });

  it("al acabar cierra la sesión local y lleva al login", async () => {
    api.changePassword.mockResolvedValue(undefined);
    await fill("old-secret", "new-secret", "new-secret");
    await click(submit());
    await waitFor(() => text().includes("Sign in to SwissJob"));
    expect(api.changePassword).toHaveBeenCalledWith("old-secret", "new-secret");
    expect(useAuthStore.getState().token).toBeNull();
  });

  it("si no coinciden o es corta, no se puede enviar", async () => {
    await fill("old-secret", "new-secret", "new-secreT");
    expect(submit().disabled).toBe(true);
    expect(text()).toContain("Passwords do not match");
    await fill("old-secret", "short", "short");
    expect(submit().disabled).toBe(true);
  });

  it("si el servidor la rechaza, lo dice y conserva la pantalla", async () => {
    api.changePassword.mockRejectedValue(new Error("Current password is incorrect"));
    await fill("bad-secret", "new-secret", "new-secret");
    await click(submit());
    await waitFor(() =>
      view.container
        .querySelector('[role="alert"]')
        ?.textContent.includes("Current password is incorrect"),
    );
    expect(submit()).toBeTruthy();
  });
});
