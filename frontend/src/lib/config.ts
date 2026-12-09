/**
 * The Vault | Front-end configuration
 * -----------------------------------------------------------------------------
 * No backend is implemented. This file names the seams a future data layer will
 * plug into, and nothing more. There is deliberately no HTTP client here: the
 * API and UI layer is still an open architecture decision, so committing to a
 * transport now would be premature.
 */

export const APP = {
  name: "The Vault",
  shortName: "Vault",
  tagline: "Institutional knowledge, cited and on-premise.",
  /** Displayed in the topbar so a demo build is never mistaken for production. */
  environment: import.meta.env.MODE,
  version: import.meta.env.VITE_APP_VERSION ?? "0.1.0-foundation",
} as const;

/**
 * Feature flags. Every one of these maps to a requirement that is either P1,
 * P2, or gated on an open architecture decision. Default off means the
 * foundation ships without implying the decision has been made.
 */
interface FeatureFlagConfig {
  readonly reranking: boolean;
  readonly deepSearchFallback: boolean;
  readonly contributeDocument: boolean;
  readonly contentGaps: boolean;
  readonly rbac: boolean;
  readonly answerInspector: boolean;
}

export const FLAGS: FeatureFlagConfig = {
  /** Reranking is optional by requirement and must be independently toggleable. */
  reranking: false,
  /** The sanitized public-web path. Ships disabled until the zero-leak gate passes. */
  deepSearchFallback: false,
  /** P1: one-click contribution of a reviewed document. */
  contributeDocument: false,
  /** P1: content-gap reporting. */
  contentGaps: false,
  /** P2: RBAC. The role claim exists; enforcement does not. */
  rbac: false,
  /** Developer-only inspector showing routing, confidence and per-stage latency. */
  answerInspector: true,
} as const;

export type FeatureFlag = keyof FeatureFlagConfig;

/** Storage keys, namespaced so nothing collides with a future embed. */
export const STORAGE_KEYS = {
  // Versioned on 2026-09-15, when light purple became the default, so a
  // stored "dark" from the navy design does not keep anyone on the old look.
  // index.html reads the same key before first paint.
  theme: "vault:theme-v2",
  motion: "vault:motion",
  sidebarCollapsed: "vault:sidebar-collapsed",
} as const;
