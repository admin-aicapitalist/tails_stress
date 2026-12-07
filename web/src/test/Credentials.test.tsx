import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { endpointPreview } from "../lib/live";

const KEY = "sk-SENTINEL-abcdefghijklmnop";

const CONFIG = {
  version: "0.1.0", project_configured: true,
  default_base_url: "https://aiplatform.googleapis.com/v1beta1/projects/proj-9/locations/global/endpoints/openapi",
  regions: ["global", "us-central1"],
  providers: ["vertex", "cloudflare", "openai_compatible"],
  models: [
    { id: "google/gemma-4-26b-a4b-it-maas", provider: "vertex", regions: ["global"], note: "MaaS" },
    { id: "@cf/meta/llama-3.1-8b-instruct", provider: "cloudflare", regions: [], note: "Workers AI" },
  ],
  request_formats: ["/chat/completions"],
  limits: { max_concurrency: 64, max_duration_s: 300, max_output_tokens: 4096 },
  auth: { ok: true, principal: "sa@example.iam.gserviceaccount.com" },
};

let posted: { url: string; body: any }[] = [];

function mockFetch() {
  posted = [];
  return vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.includes("api/config")) return { ok: true, status: 200, json: async () => CONFIG };
    if (u.includes("api/runs") && init?.method === "POST") {
      posted.push({ url: u, body: JSON.parse(String(init.body)) });
      return { ok: true, status: 200, json: async () => ({ run_id: "r1" }) };
    }
    if (u.endsWith("/events")) {
      const bytes = new TextEncoder().encode(`data: ${JSON.stringify({ type: "finished", at: 1, stats: null })}\n\n`);
      return { ok: true, status: 200, body: { getReader() {
        let sent = false;
        return { read: async () => sent ? { done: true } : ((sent = true), { done: false, value: bytes }) };
      } } };
    }
    return { ok: false, status: 404, json: async () => ({}) };
  }) as unknown as typeof fetch;
}

const openAdvanced = async () =>
  userEvent.click(await screen.findByRole("button", { name: "settings" }));

describe("endpointPreview", () => {
  it("builds the Vertex global URL", () => {
    const url = endpointPreview("vertex", { defaultBaseUrl: CONFIG.default_base_url, region: "global", accountId: "", baseUrl: "" });
    expect(url).toContain("aiplatform.googleapis.com");
    expect(url).toContain("/locations/global/");
  });

  it("prefixes the host for a regional Vertex endpoint", () => {
    const url = endpointPreview("vertex", { defaultBaseUrl: CONFIG.default_base_url, region: "us-central1", accountId: "", baseUrl: "" });
    expect(url).toContain("https://us-central1-aiplatform.googleapis.com");
  });

  it("builds the Cloudflare URL instead of mangling the Vertex one", () => {
    // The previous inline regex assumed Vertex's shape and produced nonsense here.
    const url = endpointPreview("cloudflare", { defaultBaseUrl: CONFIG.default_base_url, region: "global", accountId: "acct-7", baseUrl: "" });
    expect(url).toBe("https://api.cloudflare.com/client/v4/accounts/acct-7/ai/v1");
    expect(url).not.toContain("aiplatform");
  });

  it("an explicit base_url always wins", () => {
    const url = endpointPreview("vertex", { defaultBaseUrl: CONFIG.default_base_url, region: "global", accountId: "", baseUrl: " http://localhost:8010 " });
    expect(url).toBe("http://localhost:8010");
  });
});

describe("credentials", () => {
  beforeEach(() => { global.fetch = mockFetch(); localStorage.clear(); sessionStorage.clear(); });

  it("sends the key only in the run POST", async () => {
    render(<App />);
    await openAdvanced();
    await userEvent.selectOptions(screen.getByLabelText("auth"), "bearer");
    await userEvent.type(screen.getByLabelText("API key"), KEY);
    await userEvent.click(screen.getByRole("button", { name: /Go/ }));
    await waitFor(() => expect(posted.length).toBe(1));
    expect(posted[0].body.api_key).toBe(KEY);
    expect(posted[0].body.auth_mode).toBe("bearer");
  });

  it("never writes the key to browser storage", async () => {
    render(<App />);
    await openAdvanced();
    await userEvent.selectOptions(screen.getByLabelText("auth"), "bearer");
    await userEvent.type(screen.getByLabelText("API key"), KEY);
    await userEvent.click(screen.getByRole("button", { name: /Go/ }));
    await waitFor(() => expect(posted.length).toBe(1));
    expect(JSON.stringify(localStorage)).not.toContain("SENTINEL");
    expect(JSON.stringify(sessionStorage)).not.toContain("SENTINEL");
  });

  it("masks the key in the DOM", async () => {
    render(<App />);
    await openAdvanced();
    await userEvent.selectOptions(screen.getByLabelText("auth"), "bearer");
    const field = screen.getByLabelText("API key") as HTMLInputElement;
    expect(field.type).toBe("password");
    expect(field.autocomplete).toBe("off");
  });

  it("states plainly what happens to the key", async () => {
    render(<App />);
    await openAdvanced();
    await userEvent.selectOptions(screen.getByLabelText("auth"), "bearer");
    expect(screen.getByText(/never written to disk, logs, or the browser's storage/)).toBeInTheDocument();
  });
});

describe("provider switching", () => {
  beforeEach(() => { global.fetch = mockFetch(); localStorage.clear(); });

  it("swaps the model list and hides region for Cloudflare", async () => {
    render(<App />);
    await userEvent.selectOptions(await screen.findByLabelText("provider"), "cloudflare");
    expect((screen.getByLabelText("model") as HTMLSelectElement).value).toBe("@cf/meta/llama-3.1-8b-instruct");
    // Workers AI is not region-addressed, so offering a region would be a lie.
    expect(screen.queryByLabelText("region")).not.toBeInTheDocument();
    expect(screen.getByLabelText("account id")).toBeInTheDocument();
  });

  it("defaults Cloudflare to key auth and Vertex back to the service account", async () => {
    render(<App />);
    const providerSel = await screen.findByLabelText("provider");
    await userEvent.selectOptions(providerSel, "cloudflare");
    await openAdvanced();
    expect((screen.getByLabelText("auth") as HTMLSelectElement).value).toBe("bearer");
    await userEvent.selectOptions(providerSel, "vertex");
    expect((screen.getByLabelText("auth") as HTMLSelectElement).value).toBe("adc");
  });

  it("sends the account id for Cloudflare runs", async () => {
    render(<App />);
    await userEvent.selectOptions(await screen.findByLabelText("provider"), "cloudflare");
    await userEvent.type(screen.getByLabelText("account id"), "acct-7");
    await openAdvanced();
    await userEvent.type(screen.getByLabelText("API key"), KEY);
    await userEvent.click(screen.getByRole("button", { name: /Go/ }));
    await waitFor(() => expect(posted.length).toBe(1));
    expect(posted[0].body.account_id).toBe("acct-7");
    expect(posted[0].body.provider).toBe("cloudflare");
  });
});

describe("malformed events", () => {
  it("survives a frame with no stats instead of crashing the console", async () => {
    // A truncated or half-written SSE frame must not take the page down: the
    // run is over either way, but the user should still see what was measured.
    global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (u.includes("api/config")) return { ok: true, status: 200, json: async () => CONFIG };
      if (u.includes("api/runs") && init?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({ run_id: "r1" }) };
      }
      const frames = [
        { type: "started", at: 0, params: {} },
        { type: "tick", at: 1, stats: null },
        { type: "tick", at: 2 },
        { type: "finished", at: 3, stats: null },
      ];
      const bytes = new TextEncoder().encode(frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join(""));
      return { ok: true, status: 200, body: { getReader() {
        let sent = false;
        return { read: async () => sent ? { done: true } : ((sent = true), { done: false, value: bytes }) };
      } } };
    }) as unknown as typeof fetch;

    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Go/ }));
    // Still alive, and back to an idle state rather than stuck "running".
    await waitFor(() => expect(screen.getByRole("button", { name: /Go/ })).toBeInTheDocument());
  });
});

describe("saved settings", () => {
  beforeEach(() => { global.fetch = mockFetch(); localStorage.clear(); sessionStorage.clear(); });

  it("remembers non-secret settings across a reload", async () => {
    const { unmount } = render(<App />);
    await openAdvanced();
    await userEvent.type(screen.getByLabelText("GCP project id"), "my-proj-123");
    await userEvent.selectOptions(screen.getByLabelText("provider"), "cloudflare");
    await userEvent.type(screen.getByLabelText("account id"), "acct-7");
    unmount();

    render(<App />);
    expect((await screen.findByLabelText("account id") as HTMLInputElement).value).toBe("acct-7");
    expect((screen.getByLabelText("provider") as HTMLSelectElement).value).toBe("cloudflare");
    await openAdvanced();
    expect((screen.getByLabelText("GCP project id") as HTMLInputElement).value).toBe("my-proj-123");
  });

  it("sends the project id from settings with the run", async () => {
    render(<App />);
    await openAdvanced();
    await userEvent.type(screen.getByLabelText("GCP project id"), "my-proj-123");
    await userEvent.click(screen.getByRole("button", { name: /Go/ }));
    await waitFor(() => expect(posted.length).toBe(1));
    expect(posted[0].body.project_id).toBe("my-proj-123");
  });

  it("keeps the key only when asked to, and forgets it when unticked", async () => {
    const { unmount } = render(<App />);
    await openAdvanced();
    await userEvent.selectOptions(screen.getByLabelText("auth"), "bearer");
    await userEvent.type(screen.getByLabelText("API key"), KEY);
    expect(JSON.stringify(localStorage)).not.toContain("SENTINEL");

    await userEvent.click(screen.getByLabelText(/remember key on this device/));
    expect(JSON.stringify(localStorage)).toContain("SENTINEL");
    unmount();

    const second = render(<App />);
    await openAdvanced();
    expect((screen.getByLabelText("API key") as HTMLInputElement).value).toBe(KEY);
    await userEvent.click(screen.getByLabelText(/remember key on this device/));
    expect(JSON.stringify(localStorage)).not.toContain("SENTINEL");
    second.unmount();
  });

  it("clear saved settings wipes the key and the settings", async () => {
    render(<App />);
    await openAdvanced();
    await userEvent.type(screen.getByLabelText("GCP project id"), "my-proj-123");
    await userEvent.selectOptions(screen.getByLabelText("auth"), "bearer");
    await userEvent.type(screen.getByLabelText("API key"), KEY);
    await userEvent.click(screen.getByLabelText(/remember key on this device/));
    await userEvent.click(screen.getByRole("button", { name: "clear saved settings" }));
    expect(JSON.stringify(localStorage)).not.toContain("SENTINEL");
    expect(JSON.stringify(localStorage)).not.toContain("my-proj-123");
  });

  it("asks for a project only when the server has none and none is set", async () => {
    global.fetch = vi.fn(async (url: string) => String(url).includes("api/config")
      ? { ok: true, status: 200, json: async () => ({ ...CONFIG, project_configured: false }) }
      : { ok: false, status: 404, json: async () => ({}) }) as unknown as typeof fetch;
    render(<App />);
    expect(await screen.findByText("No project configured")).toBeInTheDocument();
    await openAdvanced();
    await userEvent.type(screen.getByLabelText("GCP project id"), "my-proj-123");
    expect(screen.queryByText("No project configured")).not.toBeInTheDocument();
  });
});
