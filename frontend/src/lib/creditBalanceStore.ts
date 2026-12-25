/**
 * KAN-216: shared credit-balance store.
 *
 * Before this, every `useCreditBalance` instance (Navbar, ProjectView,
 * VideoProductionPanel, ScriptGenerationPanel, ImagesPanel, AudioPanel) fired
 * its own GET /credits/balance on mount, so a single page render produced up
 * to 6 identical requests. This module owns the balance and the in-flight
 * request, so concurrent readers share one fetch and one cached value.
 *
 * KAN-228: the fetch is silent (never raises the page overlay) and the balance
 * is `null` until a fetch succeeds, so a failure never reads as zero credits.
 */
import { apiClient } from "./api";
import { CreditBalanceResponse } from "./credits";

type Listener = () => void;

// NOTE: getSnapshot getters must return primitives so useSyncExternalStore
// does not re-render forever on a fresh object identity.
let currentBalance: number | null = null;
let currentLoading = false;
let inflight: Promise<void> | null = null;
let lastStartedAt = 0;
let invalidationQueued = false;

const listeners = new Set<Listener>();

function notify() {
  listeners.forEach((listener) => listener());
}

async function fetchBalance(): Promise<void> {
  lastStartedAt = Date.now();
  currentLoading = true;
  notify();
  try {
    const response = await apiClient.get<CreditBalanceResponse>("/credits/balance", { silent: true });
    currentBalance = response.total_credits || 0;
  } catch {
    // Silently fail to avoid noisy toasts in global UI surfaces.
    // The last loaded balance (or "unknown") stays as it is.
  } finally {
    currentLoading = false;
    notify();
  }
}

export const creditBalanceStore = {
  getBalance: () => currentBalance,
  getLoading: () => currentLoading,

  subscribe(listener: Listener) {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },

  /**
   * Coalesce: any refresh requested while a fetch is in flight joins that
   * fetch instead of starting a second one. This is what collapses the
   * mount burst (and the CREDITS_REFRESH_EVENT fan-out) to a single call.
   */
  refresh(): Promise<void> {
    if (inflight) return inflight;
    inflight = fetchBalance().finally(() => {
      inflight = null;
    });
    return inflight;
  },

  /** Timer refresh: skip if any consumer already fetched within this interval. */
  refreshIfOlderThan(maxAgeMs: number) {
    if (Date.now() - lastStartedAt >= maxAgeMs) void this.refresh();
  },

  /**
   * A debit/refund happened. A fetch already in flight may predate it, so wait
   * for that one and fetch once more. All signals from one tick share it.
   */
  invalidate() {
    if (invalidationQueued) return;
    invalidationQueued = true;
    queueMicrotask(async () => {
      if (inflight) await inflight;
      invalidationQueued = false;
      void this.refresh();
    });
  },

  /** Test-only: drop cached state so call counts start from zero. */
  __resetForTests() {
    currentBalance = null;
    currentLoading = false;
    inflight = null;
    lastStartedAt = 0;
    invalidationQueued = false;
    listeners.clear();
  },
};
