// The views of the Follow-Up Engine (the Follow-ups section of Design Lab
// since 2026-10-27), in a file of their own so Design Lab can draw the row
// and the page file stays components-only (hot reload wants that).
// The story, then what runs today, then where it's going.
export type FollowUpView = "overview" | "sterling" | "at" | "helpers" | "both" | "plan" | "ab" | "b2" | "engine";

export const FOLLOWUP_VIEWS: { key: FollowUpView; label: string; hint: string }[] = [
  { key: "overview", label: "Overview", hint: "The story in five pictures, what's changing, what Alan decided" },
  { key: "sterling", label: "Sterling", hint: "Every Sterling follow-up today, day by day, word for word" },
  { key: "at", label: "A&T's", hint: "Every A&T follow-up today, day by day, word for word" },
  { key: "helpers", label: "Helpers", hint: "The GHL Home-folder workflows, and the ones switched off" },
  { key: "both", label: "Both boards", hint: "Live: everyone with a card on both boards" },
  { key: "plan", label: "The plan", hint: "Cardone's year of touches, the way the customer meets them" },
  { key: "ab", label: "Sterling A / B", hint: "The new A (info needed) and B (estimate sent) sequences, the shadow report and the sales switches" },
  { key: "b2", label: "Sequence B (new)", hint: "The owner's approved post-estimate follow-ups #1-9 (Dec 5), word for word, with timing and blockers. Preview only" },
  { key: "engine", label: "Engine", hint: "The dashboard's own text sender, off until the move is planned" },
];

// The two Sterling sequences have a page of their own in the left menu,
// "A&B sequence" (/ab-sequence; Alan, 2026-12-09: "make it its own tab on
// the left side"), so they come off Design Lab's Follow-ups row.
export const SEQUENCE_VIEW_KEYS: FollowUpView[] = ["ab", "b2"];
export const SEQUENCE_VIEWS = FOLLOWUP_VIEWS.filter((v) => SEQUENCE_VIEW_KEYS.includes(v.key));
export const FOLLOWUP_ROW_VIEWS = FOLLOWUP_VIEWS.filter((v) => !SEQUENCE_VIEW_KEYS.includes(v.key));

export const isFollowUpView = (s: string | null | undefined): s is FollowUpView => FOLLOWUP_VIEWS.some((v) => v.key === s);
