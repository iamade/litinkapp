/**
 * KAN-228: duplicate loading spinners.
 *
 * Renders the real App (and real providers, hooks, api client and balance
 * store) against a fetch mock whose responses are released by each test.
 */
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App, { LoadingProvider } from "./App";
import { apiClient, AUTH_EXPIRED_EVENT } from "./lib/api";
import { creditBalanceStore } from "./lib/creditBalanceStore";
import { CREDITS_REFRESH_EVENT, INSUFFICIENT_CREDITS_EVENT } from "./lib/credits";
import { useCreditBalance } from "./hooks/useCreditBalance";
import { useAudioGeneration } from "./hooks/useAudioGeneration";

// Lets a test drive ProjectView's video job outcome; otherwise the real hook runs.
const videoJob = vi.hoisted(() => ({ outcome: null as null | "isComplete" | "isFailed" }));
vi.mock("./hooks/useVideoGenerationStatus", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./hooks/useVideoGenerationStatus")>();
  return {
    ...actual,
    useVideoGenerationStatus: (id?: string) => {
      const real = actual.useVideoGenerationStatus(id);
      return videoJob.outcome ? { ...real, [videoJob.outcome]: true } : real;
    },
  };
});

type Reply = { status?: number; body?: unknown };

const USER = {
  id: "u1",
  email: "a@b.c",
  display_name: "Test User",
  roles: ["creator"],
  preferred_mode: "creator",
  onboarding_completed: true,
};
const PROJECT = {
  id: "p1",
  title: "My Project",
  input_prompt: "A story",
  project_type: "entertainment",
  status: "draft",
  artifacts: [],
  pipeline_steps: [],
};
const BOOK = {
  id: "b1",
  title: "My Book",
  book_type: "entertainment",
  status: "draft",
  user_id: "u1",
  chapters: [],
};
const DEFAULTS: Array<[string, Reply]> = [
  ["/users/me", { body: USER }],
  ["/credits/balance", { body: { total_credits: 120 } }],
  ["/plots/books/b1/overview", { status: 404, body: { detail: "Not found" } }],
  ["/books/b1", { body: BOOK }],
  ["/plots/projects/p1/overview", { status: 404, body: { detail: "Not found" } }],
  ["/projects/p1/consultation/saved", { body: { status: "none" } }],
  ["/projects/p1", { body: PROJECT }],
  ["/images", { body: { images: [] } }],
  ["/audio", { body: { audio_files: [] } }],
  ["/scripts", { body: { scripts: [] } }],
  ["video-generations", { body: { generations: [] } }],
];

let calls: string[] = [];
let holds: string[] = [];
let overrides: Record<string, Reply> = {};
let held: Array<{ url: string; release: (reply?: Reply) => void }> = [];

function replyFor(url: string): Reply {
  const override = Object.keys(overrides).find((key) => url.includes(key));
  if (override) return overrides[override];
  return DEFAULTS.find(([key]) => url.includes(key))?.[1] ?? { body: {} };
}

function toResponse({ status = 200, body = {} }: Reply) {
  return { ok: status < 400, status, json: async () => body } as Response;
}

const fetchMock = vi.fn((input: RequestInfo | URL) => {
  const url = String(input);
  calls.push(url);
  if (!holds.some((key) => url.includes(key))) {
    return Promise.resolve(toResponse(replyFor(url)));
  }
  return new Promise<Response>((resolve) => {
    held.push({ url, release: (reply) => resolve(toResponse(reply ?? replyFor(url))) });
  });
});

const count = (fragment: string) => calls.filter((url) => url.includes(fragment)).length;
const tick = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });

async function release(fragment: string, reply?: Reply) {
  const matching = held.filter((h) => h.url.includes(fragment));
  held = held.filter((h) => !h.url.includes(fragment));
  holds = holds.filter((key) => key !== fragment);
  matching.forEach((h) => h.release(reply));
  await tick();
}

/** Page progress indicators; the navbar's small initial-balance dot is asserted separately. */
const spinners = () =>
  Array.from(document.querySelectorAll(".animate-spin")).filter((el) => !el.closest("nav")).length;
const overlay = () => document.querySelector(".fixed.inset-0.bg-black");
const navBalance = () =>
  Array.from(document.querySelectorAll("nav span[aria-hidden='true']")).find(
    (el) => el.textContent === "🪙"
  )?.nextElementSibling?.textContent;

async function openProject() {
  window.history.pushState({}, "", "/project/p1");
  render(<App />);
  await tick();
}

/** Signed in, project and plot loaded, balance shown. */
async function openLoadedProject() {
  await openProject();
  await screen.findByPlaceholderText("e.g., Drama, Comedy, Action");
  await waitFor(() => expect(navBalance()).toBe("120"));
  await tick();
}

beforeEach(() => {
  calls = [];
  holds = [];
  held = [];
  overrides = {};
  videoJob.outcome = null;
  creditBalanceStore.__resetForTests();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  vi.spyOn(console, "log").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(async () => {
  for (const h of held.splice(0)) h.release();
  holds = [];
  await tick();
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("KAN-228 opening a project from the list (full page load)", () => {
  it("shows one indicator during the sign-in check", async () => {
    holds = ["/users/me"];
    await openProject();
    expect(spinners()).toBe(1);
    expect(overlay()).toBeNull();
  });

  it("shows one indicator while the project loads", async () => {
    holds = ["/projects/p1", "/credits/balance"]; // slow balance too
    await openProject();
    expect(spinners()).toBe(1);
    expect(overlay()).toBeNull();
  });

  it("shows one indicator while the Plot Overview loads", async () => {
    // Nothing else finishes after the plot request, so no race can hide the overlay.
    holds = [
      "/plots/projects/p1/overview", "/consultation/saved", "/images",
      "/audio", "/scripts", "video-generations", "/credits/balance",
    ];
    await openProject();
    await screen.findByText("Loading plot overview...");
    expect(spinners()).toBe(1);
    expect(overlay()).toBeNull();
  });
});

describe("KAN-228 plot generation keeps its own indicator", () => {
  it("shows no global overlay and exactly one indicator while the plot-generation POST runs", async () => {
    await openLoadedProject();
    holds = ["/plots/projects/p1/generate"];
    fireEvent.click(screen.getByRole("button", { name: /Generate Plot Overview/i }));
    await waitFor(() => expect(screen.getByText("Generating Plot...")).toBeInTheDocument());
    expect(count("/plots/projects/p1/generate")).toBe(1);
    expect(overlay()).toBeNull();
    expect(spinners()).toBe(1);
    await release("/plots/projects/p1/generate", {
      body: { plot_overview: { logline: "A logline", themes: [], characters: [] } },
    });
  });
});

describe("KAN-228 book plot generation keeps its own indicator", () => {
  it("shows no global overlay and one inline indicator while the book plot-generation POST runs", async () => {
    window.history.pushState({}, "", "/book/b1");
    render(<App />);
    const button = await screen.findByRole("button", { name: /Generate Plot/i });
    await tick();
    holds = ["/plots/books/b1/generate"];
    fireEvent.click(button);
    await waitFor(() => expect(screen.getByText("Generating...")).toBeInTheDocument());
    expect(count("/plots/books/b1/generate")).toBe(1);
    expect(overlay()).toBeNull();
    expect(spinners()).toBe(1);
    await release("/plots/books/b1/generate", {
      body: { id: "po1", book_id: "b1", logline: "A logline", themes: [], characters: [] },
    });
  });
});

describe("KAN-228 balance refresh is a background operation", () => {
  it("initial load uses only a small local indicator, never a zero", async () => {
    holds = ["/credits/balance"];
    await openProject();
    await screen.findByPlaceholderText("e.g., Drama, Comedy, Action");
    await tick();
    expect(overlay()).toBeNull();
    expect(screen.getByRole("status", { name: "Loading balance" })).toBeInTheDocument();
    expect(navBalance()).not.toBe("0");
    expect(count("/credits/balance")).toBe(1);
    await release("/credits/balance");
    expect(navBalance()).toBe("120");
    expect(document.querySelectorAll(".animate-spin")).toHaveLength(0);
  });

  it("a slow focus refresh keeps content, input, focus, scroll and last balance", async () => {
    await openLoadedProject();
    const input = screen.getByPlaceholderText("e.g., Drama, Comedy, Action") as HTMLInputElement;
    input.focus();
    fireEvent.change(input, { target: { value: "Noir" } });
    document.documentElement.scrollTop = 250;

    holds = ["/credits/balance"];
    const before = count("/credits/balance");
    act(() => {
      for (let i = 0; i < 5; i += 1) window.dispatchEvent(new Event("focus"));
    });
    await tick();

    expect(count("/credits/balance")).toBe(before + 1);
    expect(overlay()).toBeNull();
    expect(document.querySelectorAll(".animate-spin")).toHaveLength(0);
    expect(navBalance()).toBe("120");
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe("Noir");
    expect(document.documentElement.scrollTop).toBe(250);

    await release("/credits/balance", { body: { total_credits: 90 } });
    expect(navBalance()).toBe("90");
    expect(screen.getByPlaceholderText("e.g., Drama, Comedy, Action")).toBe(input);
  });

  it("a failed initial fetch says unavailable instead of zero", async () => {
    overrides["/credits/balance"] = { status: 500, body: { detail: "boom" } };
    await openProject();
    await screen.findByPlaceholderText("e.g., Drama, Comedy, Action");
    await tick();
    expect(overlay()).toBeNull();
    expect(navBalance()).toBe("—");
  });

  it("a failed refresh keeps the last loaded balance", async () => {
    await openLoadedProject();
    overrides["/credits/balance"] = { status: 500, body: { detail: "boom" } };
    act(() => { window.dispatchEvent(new Event("focus")); });
    await tick();
    expect(overlay()).toBeNull();
    expect(navBalance()).toBe("120");
  });

  it("repeated idle refreshes: one request per interval even with staggered consumers", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    const first = renderHook(() => useCreditBalance({ refreshIntervalMs: 1000 * 45 }));
    await tick();
    act(() => { vi.advanceTimersByTime(10_000); });
    const second = renderHook(() => useCreditBalance({ refreshIntervalMs: 1000 * 45 }));
    await tick();
    const before = count("/credits/balance");
    for (let i = 0; i < 3; i += 1) {
      act(() => { vi.advanceTimersByTime(35_000); });
      await tick();
      act(() => { vi.advanceTimersByTime(10_000); });
      await tick();
    }
    expect(count("/credits/balance") - before).toBe(3);
    first.unmount();
    second.unmount();
  });

  it("a debit/refund signalled during an in-flight fetch triggers one follow-up", async () => {
    const hooks = [0, 1, 2].map(() => renderHook(() => useCreditBalance()));
    await tick();
    holds = ["/credits/balance"];
    act(() => { window.dispatchEvent(new Event("focus")); });
    const before = count("/credits/balance");
    act(() => {
      window.dispatchEvent(new Event(CREDITS_REFRESH_EVENT));
      window.dispatchEvent(new Event(CREDITS_REFRESH_EVENT));
    });
    await tick();
    expect(count("/credits/balance")).toBe(before);
    overrides["/credits/balance"] = { body: { total_credits: 70 } };
    // The stale response was computed before the debit.
    await release("/credits/balance", { body: { total_credits: 120 } });
    await tick();
    expect(count("/credits/balance")).toBe(before + 1);
    expect(hooks[0].result.current.balance).toBe(70);
    hooks.forEach((h) => h.unmount());
  });

  it("a failed audio generation (refund) refreshes the balance", async () => {
    overrides["video-generation"] = { body: { generation_status: "failed" } };
    const onRefresh = vi.fn();
    window.addEventListener(CREDITS_REFRESH_EVENT, onRefresh);
    const hook = renderHook(() =>
      useAudioGeneration({ chapterId: "c1", videoGenerationId: "g1" })
    );
    await waitFor(() => expect(onRefresh).toHaveBeenCalled());
    window.removeEventListener(CREDITS_REFRESH_EVENT, onRefresh);
    hook.unmount();
  });

  it("a generate request refreshes the balance after the debit, without an extra overlay", async () => {
    const hook = renderHook(() => useCreditBalance());
    await waitFor(() => expect(hook.result.current.balance).toBe(120));
    overrides["/credits/balance"] = { body: { total_credits: 100 } };
    await act(async () => { await apiClient.post("/ai/generate-thing", {}); });
    await waitFor(() => expect(hook.result.current.balance).toBe(100));
    hook.unmount();
  });

  it.each(["isComplete", "isFailed"] as const)(
    "video job %s on the project page refreshes the balance",
    async (outcome) => {
      videoJob.outcome = outcome;
      const onRefresh = vi.fn();
      window.addEventListener(CREDITS_REFRESH_EVENT, onRefresh);
      await openProject();
      await waitFor(() => expect(onRefresh).toHaveBeenCalled());
      window.removeEventListener(CREDITS_REFRESH_EVENT, onRefresh);
    }
  );

  it("keeps auth-expiry handling on the balance request", async () => {
    overrides["/credits/balance"] = { status: 401 };
    overrides["/auth/refresh"] = { status: 401 };
    const onExpired = vi.fn();
    window.addEventListener(AUTH_EXPIRED_EVENT, onExpired);
    const hook = renderHook(() => useCreditBalance());
    await waitFor(() => expect(onExpired).toHaveBeenCalled());
    window.removeEventListener(AUTH_EXPIRED_EVENT, onExpired);
    expect(hook.result.current.balance).toBeNull();
    hook.unmount();
  });
});

describe("KAN-228 callers without their own loader keep the overlay", () => {
  it("project list: one overlay while the list loads", async () => {
    holds = ["/projects/"];
    window.history.pushState({}, "", "/creator");
    render(<App />);
    await tick();
    expect(overlay()).not.toBeNull();
    expect(spinners()).toBe(1);
    await release("/projects/", { body: [] });
    expect(spinners()).toBe(0);
  });
});

describe("KAN-228 overlay tracks every foreground request", () => {
  const renderProvider = () => render(<LoadingProvider><div /></LoadingProvider>);

  it("stays up until the last overlapping request finishes", async () => {
    renderProvider();
    holds = ["/one", "/two"];
    let one!: Promise<unknown>;
    let two!: Promise<unknown>;
    act(() => {
      one = apiClient.get("/one");
      two = apiClient.post("/two", {});
    });
    expect(spinners()).toBe(1);
    await release("/one");
    await one;
    expect(spinners()).toBe(1);
    await release("/two");
    await two;
    expect(spinners()).toBe(0);
  });

  it("is not hidden or raised by background requests, including failures", async () => {
    renderProvider();
    holds = ["/front", "/credits/balance"];
    let front!: Promise<unknown>;
    act(() => { void creditBalanceStore.refresh(); });
    await tick();
    expect(overlay()).toBeNull();
    act(() => { front = apiClient.get("/front"); });
    await release("/credits/balance", { status: 500 });
    expect(spinners()).toBe(1);
    await release("/front");
    await front;
    expect(spinners()).toBe(0);
  });

  it("keeps the insufficient-credits event on a 402", async () => {
    overrides["/paid"] = { status: 402, body: { detail: { message: "no", balance: 1, required: 5 } } };
    const onInsufficient = vi.fn();
    window.addEventListener(INSUFFICIENT_CREDITS_EVENT, onInsufficient);
    renderProvider();
    await act(async () => {
      await expect(apiClient.post("/paid", {})).rejects.toThrow("[402]");
    });
    expect(onInsufficient.mock.calls[0][0].detail).toMatchObject({ balance: 1, required: 5 });
    expect(spinners()).toBe(0);
    window.removeEventListener(INSUFFICIENT_CREDITS_EVENT, onInsufficient);
  });
});
