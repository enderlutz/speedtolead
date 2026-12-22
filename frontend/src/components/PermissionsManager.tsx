import { useEffect, useMemo, useState, useCallback } from "react";
import { api, getCurrentUser, isImpersonating, startImpersonation, type AdminUser, type LoginEventRow, type PermissionCatalog } from "@/lib/api";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { toast } from "sonner";
import { Users, Trash2, Plus, ChevronDown, ChevronRight, ShieldCheck, Loader2, LogIn, History } from "lucide-react";

const ROLE_LABEL: Record<string, string> = {
  admin: "Admin",
  va: "Office (VA)",
  worker: "Worker",
  social: "Social media",
};

// Houston time, short: "Dec 21, 4:02 PM".
function whenHouston(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("en-US", {
    timeZone: "America/Chicago", month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  });
}

const LOGIN_KIND: Record<string, { label: string; tone: string }> = {
  login: { label: "Logged in", tone: "text-emerald-700 dark:text-emerald-400" },
  app_open: { label: "Opened the app", tone: "text-muted-foreground" },
  wrong_password: { label: "Wrong password", tone: "text-amber-700 dark:text-amber-400" },
  blocked: { label: "Blocked (account off)", tone: "text-red-600 dark:text-red-400" },
  unknown_user: { label: "Unknown name", tone: "text-amber-700 dark:text-amber-400" },
  admin_switch: { label: "Admin used Log in as", tone: "text-muted-foreground" },
};

// Every login try and app open, newest first (Alan, 2026-12-22).
function LoginHistory({ users }: { users: AdminUser[] }) {
  const [who, setWho] = useState("");
  const [rows, setRows] = useState<LoginEventRow[] | null>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    let live = true;
    setRows(null);
    setErr("");
    api.loginHistory(who, 200)
      .then((r) => { if (live) setRows(r.events); })
      .catch(() => { if (live) setErr("Couldn't load login history."); });
    return () => { live = false; };
  }, [who]);

  const nameOf = (e: LoginEventRow) => {
    if (!e.username) return e.typed ? `"${e.typed}"` : "Unknown";
    const u = users.find((x) => x.username === e.username);
    return u?.display_name || e.name || e.username;
  };

  return (
    <div className="space-y-3">
      <label className="text-sm flex items-center gap-2">
        <span className="text-muted-foreground">Person</span>
        <select
          value={who}
          onChange={(e) => setWho(e.target.value)}
          className="h-11 min-w-[12rem] rounded border bg-background px-2 text-sm"
        >
          <option value="">Everyone</option>
          {[...users].sort((a, b) => (a.display_name || a.username).localeCompare(b.display_name || b.username)).map((u) => (
            <option key={u.id} value={u.username}>{u.display_name || u.username}{u.disabled ? " (off)" : ""}</option>
          ))}
        </select>
      </label>
      {err && <p className="text-sm text-red-600">{err}</p>}
      {!err && rows === null && (
        <p className="text-sm text-muted-foreground flex items-center gap-2"><Loader2 className="h-4 w-4 animate-spin" /> Loading…</p>
      )}
      {rows && rows.length === 0 && (
        <p className="text-sm text-muted-foreground">Nothing yet. History starts from December 22, 2026; older logins were never saved.</p>
      )}
      {rows && rows.length > 0 && (
        <ul className="divide-y rounded-md border">
          {rows.map((e) => {
            const k = LOGIN_KIND[e.kind] || { label: e.kind, tone: "text-muted-foreground" };
            return (
              <li key={e.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 px-3 py-2 text-sm">
                <span className="w-32 shrink-0 tabular-nums text-muted-foreground">{whenHouston(e.at)}</span>
                <span className="font-medium">{nameOf(e)}</span>
                <span className={k.tone}>{k.label}{e.by_admin ? ` (${e.by_admin})` : ""}</span>
                <span className="ml-auto text-xs text-muted-foreground">{[e.device, e.ip].filter(Boolean).join(" · ")}</span>
              </li>
            );
          })}
        </ul>
      )}
      <p className="text-xs text-muted-foreground">
        Shows logins, wrong passwords, blocked tries, and each time someone opens the app (once per 10 minutes). Houston time. Passwords are never saved.
      </p>
    </div>
  );
}

// A reusable views+actions toggle grid bound to a draft map.
function PermGrid({
  catalog, draft, onToggle, disabled,
}: {
  catalog: PermissionCatalog;
  draft: Record<string, boolean>;
  onToggle: (key: string, value: boolean) => void;
  disabled?: boolean;
}) {
  const group = (title: string, items: { key: string; label: string }[]) => (
    <div>
      <p className="text-[11px] font-semibold text-muted-foreground uppercase tracking-wide mb-1">{title}</p>
      <div className="grid grid-cols-2 gap-x-3 gap-y-1">
        {items.map((it) => (
          <label key={it.key} className={`flex items-center gap-2 text-xs ${disabled ? "opacity-60" : "cursor-pointer"}`}>
            <input
              type="checkbox"
              checked={!!draft[it.key]}
              disabled={disabled}
              onChange={(e) => onToggle(it.key, e.target.checked)}
              className="h-3.5 w-3.5"
            />
            {it.label}
          </label>
        ))}
      </div>
    </div>
  );
  return (
    <div className="space-y-2">
      {group("Pages", catalog.views)}
      {group("Actions", catalog.actions)}
    </div>
  );
}

function UserRow({
  u, catalog, currentUsername, onChanged,
}: {
  u: AdminUser;
  catalog: PermissionCatalog;
  currentUsername: string;
  onChanged: () => void;
}) {
  const isAdminAccount = u.role === "admin";
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<Record<string, boolean>>(u.effective);
  const [role, setRole] = useState(u.role);
  const [seeAll, setSeeAll] = useState(u.see_all_jobs);
  // Clock in to start the day: off for someone paid per job (Alan, 2026-10-16).
  const [clockIn, setClockIn] = useState(!u.no_clock_in);
  // Crew screens in Spanish for a Spanish speaker (Alan, 2026-10-16).
  const [spanish, setSpanish] = useState(!!u.spanish);
  // Their usual hourly rate: pay on a job defaults to it (Alan, 2026-10-20).
  const [rate, setRate] = useState(u.hourly_rate ? String(u.hourly_rate) : "");
  // Day-rate workers (Alan, 2026-12-20: "$180 bucks 7am-5pm"): storage-unit
  // taps instead of typed hours.
  const [dayRate, setDayRate] = useState(u.day_rate ? String(u.day_rate) : "");
  const [dayHours, setDayHours] = useState(u.day_hours || "07:00-17:00");
  // Their name as everyone sees it ("Chris Moran"); the login stays the same.
  const [displayName, setDisplayName] = useState(u.display_name || "");
  // Set a new password (a forgotten one can't be read back; it's stored scrambled).
  const [newPassword, setNewPassword] = useState("");
  const [jobTitle, setJobTitle] = useState(u.job_title || "");
  const [saving, setSaving] = useState(false);

  // Re-seed the draft from role defaults when the role changes, so the grid
  // reflects the new role's baseline (admin can then tweak from there).
  const roleDefaults = catalog.role_defaults[role] || {};
  const reseedForRole = (newRole: string) => {
    setRole(newRole);
    setDraft({ ...(catalog.role_defaults[newRole] || {}), ...u.overrides });
  };

  const save = async () => {
    setSaving(true);
    try {
      // Only persist toggles that differ from the (new) role default.
      const overrides: Record<string, boolean> = {};
      for (const k of Object.keys(draft)) {
        if (!!draft[k] !== !!roleDefaults[k]) overrides[k] = !!draft[k];
      }
      await api.updateUser(u.id, { role, see_all_jobs: seeAll, no_clock_in: !clockIn, spanish, hourly_rate: Math.max(0, parseFloat(rate) || 0), ...(role === "worker" ? { day_rate: Math.max(0, parseFloat(dayRate) || 0), day_hours: (parseFloat(dayRate) || 0) > 0 ? dayHours.trim() : "" } : {}), job_title: jobTitle, permissions: overrides, display_name: displayName.trim() || u.username, ...(newPassword.trim() ? { password: newPassword.trim() } : {}) });
      if (newPassword.trim()) { toast.success(`New password set. ${u.display_name || u.username} logs in as ${u.username}.`); setNewPassword(""); }
      toast.success(`Saved ${u.display_name || u.username}`);
      onChanged();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to save");
    } finally {
      setSaving(false);
    }
  };

  const remove = async () => {
    if (!confirm(`Delete account "${u.username}"? This can't be undone.`)) return;
    try {
      await api.deleteUser(u.id);
      toast.success("Account deleted");
      onChanged();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to delete");
    }
  };

  const switchTo = async () => {
    if (!confirm(`Switch to ${u.display_name || u.username}'s account? You'll act as them until you return to your own account.`)) return;
    try {
      const r = await api.impersonateUser(u.id);
      startImpersonation(r.token);
      window.location.assign("/");   // reload as the target user, land on their home
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't switch accounts");
    }
  };

  return (
    <div className="border rounded-md">
      <div className="flex items-center gap-2 p-2">
        <button onClick={() => setOpen((o) => !o)} className="text-muted-foreground hover:text-foreground">
          {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        </button>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium truncate">
            {u.display_name || u.username}
            {u.username === currentUsername && <span className="ml-1.5 text-[10px] text-muted-foreground">(you)</span>}
          </div>
          <div className="text-[11px] text-muted-foreground truncate">
            @{u.username}
            {u.last_login_at ? ` · Last in ${whenHouston(u.last_login_at)}` : " · No login saved yet"}
          </div>
        </div>
        {u.disabled && (
          <span className="text-[10px] uppercase tracking-wide bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-300 px-1.5 py-0.5 rounded" title="Turned off: can't log in">Off</span>
        )}
        <span
          className="text-[10px] uppercase tracking-wide bg-muted px-1.5 py-0.5 rounded"
          title={u.job_title ? `Job title. Access is still ${ROLE_LABEL[u.role] || u.role}.` : undefined}
        >{u.job_title || ROLE_LABEL[u.role] || u.role}</span>
        {u.username !== currentUsername && u.role !== "admin" && getCurrentUser()?.role === "admin" && !isImpersonating() && (
          <button onClick={switchTo} className="inline-flex h-9 shrink-0 items-center gap-1 rounded-md bg-primary/10 px-2.5 text-xs font-semibold text-primary hover:bg-primary/20" title={`See exactly what ${u.display_name || u.username} sees`}>
            <LogIn className="h-3.5 w-3.5" /> Log in as {(u.display_name || u.username).split(" ")[0]}
          </button>
        )}
        {u.username !== currentUsername && (
          <button onClick={remove} className="text-red-600 hover:text-red-700" title="Delete account">
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        )}
      </div>

      {open && (
        <div className="border-t p-3 space-y-3">
          <div className="flex flex-wrap items-center gap-3">
            <label className="text-xs flex items-center gap-1.5">
              <span className="text-muted-foreground">Type</span>
              <select
                value={role}
                onChange={(e) => reseedForRole(e.target.value)}
                className="text-xs rounded border bg-background px-1.5 py-1"
              >
                {catalog.roles.map((r) => <option key={r} value={r}>{ROLE_LABEL[r] || r}</option>)}
              </select>
            </label>
            <label className="text-xs flex items-center gap-1.5">
              <span className="text-muted-foreground">Title</span>
              <input
                value={jobTitle}
                onChange={(e) => setJobTitle(e.target.value)}
                placeholder={ROLE_LABEL[role] || role}
                maxLength={40}
                className="text-xs rounded border bg-background px-1.5 py-1 w-32"
              />
            </label>
            <label className="text-xs flex items-center gap-1.5">
              New password
              <input value={newPassword} onChange={(e) => setNewPassword(e.target.value)} placeholder="Leave blank to keep it" type="text" autoComplete="off"
                     className="text-sm rounded border bg-background px-1.5 py-1 w-44" />
            </label>
            <label className="text-xs flex items-center gap-1.5">
              Name
              <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="First Last"
                     className="text-sm rounded border bg-background px-1.5 py-1 w-40" />
            </label>
            <label className="text-xs flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={seeAll} onChange={(e) => setSeeAll(e.target.checked)} className="h-3.5 w-3.5" />
              See all jobs (manager)
            </label>
            <label className="text-xs flex items-center gap-1.5 cursor-pointer" title="Untick for someone paid a flat amount per job, not by the hour">
              <input type="checkbox" checked={clockIn} onChange={(e) => setClockIn(e.target.checked)} className="h-3.5 w-3.5" />
              Clock in to start the day <span className="text-muted-foreground">(untick if paid per job)</span>
            </label>
            <label className="text-xs flex items-center gap-1.5 cursor-pointer" title="Their crew screens show in Spanish">
              <input type="checkbox" checked={spanish} onChange={(e) => setSpanish(e.target.checked)} className="h-3.5 w-3.5" />
              Español <span className="text-muted-foreground">(their screens in Spanish)</span>
            </label>
            {role === "worker" ? (
              <label className="text-xs flex items-center gap-1.5" title="Pay on every job defaults to this until the office sets something else">
                Hourly rate $
                <input type="number" inputMode="decimal" min={0} step="0.5" value={rate} onChange={(e) => setRate(e.target.value)}
                       className="h-7 w-20 rounded-md border border-input bg-background px-2 text-sm tabular-nums" placeholder="16" />
                <span className="text-muted-foreground">/hr (job pay defaults to it)</span>
              </label>
            ) : null}
            {role === "worker" ? (
              <label className="text-xs flex items-center gap-1.5" title="Paid by the day: they tap Start my day and End my day at the storage unit instead of typing hours">
                Day rate $
                <input type="number" inputMode="decimal" min={0} step="5" value={dayRate} onChange={(e) => setDayRate(e.target.value)}
                       className="h-7 w-20 rounded-md border border-input bg-background px-2 text-sm tabular-nums" placeholder="0" />
                <span className="text-muted-foreground">/day, hours</span>
                <input value={dayHours} onChange={(e) => setDayHours(e.target.value)} placeholder="07:00-17:00"
                       className="h-7 w-28 rounded-md border border-input bg-background px-2 text-sm tabular-nums" />
              </label>
            ) : null}
          </div>

          <p className="text-[11px] text-muted-foreground">
            Title is a label only — what they can actually see is set by Type and the toggles below.
          </p>

          {isAdminAccount ? (
            <p className="text-xs text-muted-foreground flex items-center gap-1">
              <ShieldCheck className="h-3.5 w-3.5" /> Admins always have full access — page/action toggles don't apply.
            </p>
          ) : (
            <PermGrid catalog={catalog} draft={draft} onToggle={(k, v) => setDraft((d) => ({ ...d, [k]: v }))} />
          )}

          <div className="flex justify-end">
            <Button size="sm" onClick={save} disabled={saving}>
              {saving ? "Saving…" : "Save"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function CreateUserForm({ catalog, onCreated }: { catalog: PermissionCatalog; onCreated: () => void }) {
  const [open, setOpen] = useState(false);
  // First and last name (Alan, 2026-10-15: "Username / Display name" turned
  // Chris Moran into a login of "Chris" called "Moran"). The login is the two
  // names run together, which he can change before creating.
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [username, setUsername] = useState("");
  const [usernameTouched, setUsernameTouched] = useState(false);
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("worker");
  const [seeAll, setSeeAll] = useState(false);
  const [saving, setSaving] = useState(false);
  const autoUsername = `${first}${last}`.replace(/[^A-Za-z0-9]/g, "");
  const login = usernameTouched ? username : autoUsername;
  const displayName = `${first.trim()} ${last.trim()}`.trim();

  const reset = () => {
    setFirst(""); setLast(""); setUsername(""); setUsernameTouched(false); setPassword(""); setRole("worker"); setSeeAll(false);
  };

  const create = async () => {
    if (!first.trim()) { toast.error("Type their first name"); return; }
    if (!login.trim() || !password) { toast.error("A login and a password are needed"); return; }
    setSaving(true);
    try {
      await api.createUser({
        username: login.trim(),
        password,
        display_name: displayName,
        role,
        see_all_jobs: seeAll,
      });
      toast.success(`Account made for ${displayName}. They log in as ${login.trim()}.`);
      reset();
      setOpen(false);
      onCreated();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to create account");
    } finally {
      setSaving(false);
    }
  };

  if (!open) {
    return (
      <Button size="sm" variant="outline" onClick={() => setOpen(true)}>
        <Plus className="h-3.5 w-3.5 mr-1" /> Create account
      </Button>
    );
  }

  return (
    <div className="border rounded-md p-3 space-y-2 bg-muted/30">
      <p className="text-sm font-medium">New account</p>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
        <input value={first} onChange={(e) => setFirst(e.target.value)} placeholder="First name" autoComplete="off" className="text-sm rounded border bg-background px-2 py-1" />
        <input value={last} onChange={(e) => setLast(e.target.value)} placeholder="Last name" autoComplete="off" className="text-sm rounded border bg-background px-2 py-1" />
        <label className="text-[11px] text-muted-foreground sm:col-span-2">
          They log in as
          <input value={login} onChange={(e) => { setUsername(e.target.value); setUsernameTouched(true); }} placeholder="Login"
                 autoComplete="off" className="ml-1.5 text-sm text-foreground rounded border bg-background px-2 py-1" />
        </label>
        <input value={password} onChange={(e) => setPassword(e.target.value)} placeholder="Password" type="text" className="text-sm rounded border bg-background px-2 py-1" />
        <select value={role} onChange={(e) => setRole(e.target.value)} className="text-sm rounded border bg-background px-2 py-1">
          {catalog.roles.map((r) => <option key={r} value={r}>{ROLE_LABEL[r] || r}</option>)}
        </select>
      </div>
      <label className="text-xs flex items-center gap-1.5 cursor-pointer">
        <input type="checkbox" checked={seeAll} onChange={(e) => setSeeAll(e.target.checked)} className="h-3.5 w-3.5" />
        See all jobs (manager)
      </label>
      <p className="text-[11px] text-muted-foreground">Permissions start from the selected type's defaults; fine-tune them after creating.</p>
      <div className="flex justify-end gap-2">
        <Button size="sm" variant="outline" onClick={() => { setOpen(false); reset(); }} disabled={saving}>Cancel</Button>
        <Button size="sm" onClick={create} disabled={saving}>{saving ? "Creating…" : "Create"}</Button>
      </div>
    </div>
  );
}

function RoleDefaultsEditor({ catalog, onSaved }: { catalog: PermissionCatalog; onSaved: () => void }) {
  // Editable defaults for the non-admin roles (admin is always full access).
  const editableRoles = catalog.roles.filter((r) => r !== "admin");
  const [active, setActive] = useState(editableRoles[0] || "va");
  const [draft, setDraft] = useState<Record<string, boolean>>({ ...(catalog.role_defaults[active] || {}) });
  const [saving, setSaving] = useState(false);

  const pickRole = (r: string) => { setActive(r); setDraft({ ...(catalog.role_defaults[r] || {}) }); };

  const save = async () => {
    setSaving(true);
    try {
      await api.setRoleDefaults(active, draft);
      toast.success(`Saved ${ROLE_LABEL[active] || active} defaults`);
      onSaved();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to save defaults");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-2">
      <div className="inline-flex border rounded-md">
        {editableRoles.map((r) => (
          <button
            key={r}
            onClick={() => pickRole(r)}
            className={`px-2.5 py-1 text-xs ${active === r ? "bg-muted font-medium" : "hover:bg-muted"}`}
          >
            {ROLE_LABEL[r] || r}
          </button>
        ))}
      </div>
      <p className="text-[11px] text-muted-foreground">
        Defaults apply to every {ROLE_LABEL[active] || active} account that doesn't have a per-account override for that toggle.
      </p>
      <PermGrid catalog={catalog} draft={draft} onToggle={(k, v) => setDraft((d) => ({ ...d, [k]: v }))} />
      <div className="flex justify-end">
        <Button size="sm" onClick={save} disabled={saving}>{saving ? "Saving…" : "Save defaults"}</Button>
      </div>
    </div>
  );
}

export default function PermissionsManager() {
  const me = getCurrentUser();
  const [catalog, setCatalog] = useState<PermissionCatalog | null>(null);
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [loading, setLoading] = useState(true);

  const loadUsers = useCallback(() => {
    api.listUsers().then((r) => setUsers(r.users)).catch(() => toast.error("Failed to load users"));
  }, []);

  const loadCatalog = useCallback(() => {
    return api.getPermissionCatalog().then(setCatalog).catch(() => toast.error("Failed to load permission catalog"));
  }, []);

  useEffect(() => {
    Promise.all([loadCatalog(), api.listUsers().then((r) => setUsers(r.users))])
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [loadCatalog]);

  const sortedUsers = useMemo(
    () => [...users].sort((a, b) => (a.role === "admin" ? -1 : 1) - (b.role === "admin" ? -1 : 1) || a.username.localeCompare(b.username)),
    [users],
  );

  if (loading) {
    return <div className="py-10 text-center text-sm text-muted-foreground flex items-center justify-center gap-2"><Loader2 className="h-4 w-4 animate-spin" /> Loading…</div>;
  }
  if (!catalog) {
    return <p className="text-sm text-muted-foreground">Couldn't load the permission catalog.</p>;
  }

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm sm:text-base flex items-center gap-2">
            <Users className="h-4 w-4" /> Accounts
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <CreateUserForm catalog={catalog} onCreated={loadUsers} />
          <div className="space-y-2">
            {sortedUsers.map((u) => (
              <UserRow key={u.id} u={u} catalog={catalog} currentUsername={me?.sub || ""} onChanged={loadUsers} />
            ))}
          </div>
        </CardContent>
      </Card>

      {me?.role === "admin" && (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm sm:text-base flex items-center gap-2">
              <History className="h-4 w-4" /> Login history
            </CardTitle>
          </CardHeader>
          <CardContent>
            <LoginHistory users={users} />
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm sm:text-base flex items-center gap-2">
            <ShieldCheck className="h-4 w-4" /> Role defaults
          </CardTitle>
        </CardHeader>
        <CardContent>
          <RoleDefaultsEditor catalog={catalog} onSaved={() => loadCatalog().then(loadUsers)} />
        </CardContent>
      </Card>

      <p className="text-[11px] text-muted-foreground">
        Permission changes take effect when the affected user next logs in. Admins always retain full access.
      </p>
    </div>
  );
}
