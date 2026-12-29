// @vitest-environment jsdom
/** R-28: entrar (o registrarse) no hereda la caché de la cuenta anterior. */
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import { buttonByText, click, render, waitFor } from "../test/dom";

const session = { access_token: "tok-b", refresh_token: "rt-b", user: { id: "b" } };
vi.mock("../config/api", () => ({
  endsSession: () => false,
  authApi: { login: async () => session, register: async () => session },
}));

const { useLogin, useRegister } = await import("./useAuth");
const { default: useAuthStore } = await import("../stores/authStore");

function Harness({ hook }) {
  const { mutate } = hook();
  return <button onClick={() => mutate({})}>go</button>;
}

let view;
afterEach(() => {
  useAuthStore.getState().logout();
  return view?.unmount();
});

describe("entrada de una cuenta (R-28)", () => {
  it.each([
    ["useLogin", useLogin],
    ["useRegister", useRegister],
  ])("%s vacía la caché", async (_name, hook) => {
    const client = new QueryClient();
    client.setQueryData(["profile"], { title: "de la cuenta A" });
    view = await render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <Harness hook={hook} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await click(buttonByText(view.container, "go"));
    await waitFor(() => useAuthStore.getState().token === "tok-b");
    expect(client.getQueryData(["profile"])).toBeUndefined();
  });
});
