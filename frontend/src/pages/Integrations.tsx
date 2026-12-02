import { useEffect, useMemo, useState, type FormEvent } from "react";
import { api, ApiError } from "../api/client";
import { clientSetups, mcpUrl, type ClientId } from "../lib/mcp";
import type { ApiKey } from "../types";

// navigator.clipboard only exists on HTTPS (or localhost); plain-HTTP installs fall back
// to the legacy copy command.
async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      area.remove();
    }
  }
}

function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [state, setState] = useState<"idle" | "done" | "failed">("idle");
  return (
    <button
      type="button"
      className="copy-btn"
      aria-label={label}
      title={label}
      onClick={async () => {
        setState((await copyText(text)) ? "done" : "failed");
        setTimeout(() => setState("idle"), 2500);
      }}
    >
      {state === "done" ? "Copied" : state === "failed" ? "Select and copy" : "Copy"}
    </button>
  );
}

function CodeBlock({ label, text }: { label: string; text: string }) {
  return (
    <div className="code-block">
      <div className="code-head">
        <span className="muted small">{label}</span>
        <CopyButton text={text} label={`Copy ${label}`} />
      </div>
      <pre>
        <code>{text}</code>
      </pre>
    </div>
  );
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" });
}

// Account → AI tools (/integrations): API keys plus copy-paste setup for MCP clients.
export default function Integrations() {
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [name, setName] = useState("");
  const [created, setCreated] = useState<ApiKey | null>(null);
  const [client, setClient] = useState<ClientId>("claude-code");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const url = mcpUrl(api.baseUrl, window.location.origin);
  const setups = useMemo(() => clientSetups(url, created?.key ?? null), [url, created]);
  const setup = setups.find((s) => s.id === client) ?? setups[0];

  const load = () =>
    api
      .get<ApiKey[]>("/api/api-keys")
      .then(setKeys)
      .catch((err) =>
        setError(err instanceof ApiError ? err.message : "Couldn't load your API keys"),
      );
  useEffect(() => {
    void load();
  }, []);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      setCreated(await api.post<ApiKey>("/api/api-keys", { name: name.trim() || setup.name }));
      setName("");
      void load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't create the key");
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (key: ApiKey) => {
    if (!window.confirm(`Revoke “${key.name}”? Anything using it stops working.`)) return;
    try {
      await api.del(`/api/api-keys/${key.id}`);
      if (created?.id === key.id) setCreated(null);
      void load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't revoke the key");
    }
  };

  return (
    <div className="page narrow">
      <h1>AI tools</h1>
      <p className="subtitle">
        Let Claude, Copilot, Cursor and other AI assistants search your archive and manage
        what you track.
      </p>

      <div className="card">
        <h2>1. Create an API key</h2>
        <p className="muted small">
          A key acts as you (it can't change your password or make more keys). Make one per app
          so you can revoke them separately. Changing your password doesn't revoke keys: revoke
          any key you think has leaked.
        </p>
        {error && <div className="alert error">{error}</div>}
        {created?.key && (
          <div className="alert success">
            <strong>Copy this key now. It won't be shown again.</strong>
            <div className="dns-field key-field">
              <span className="small">Key</span>
              <code>{created.key}</code>
              <CopyButton text={created.key} label="Copy key" />
            </div>
            <div className="small">The setup below now includes it.</div>
          </div>
        )}
        <form className="row nowrap" onSubmit={create}>
          <input
            type="text"
            placeholder={`Key name, e.g. ${setup.name}`}
            aria-label="Key name"
            maxLength={120}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <button className="btn" disabled={busy}>
            Create key
          </button>
        </form>
        {keys.length > 0 && (
          <div className="key-list">
            {keys.map((k) => (
              <div key={k.id} className="key-row">
                <div className="key-meta">
                  <div className="name">{k.name}</div>
                  <div className="muted small">
                    <code>{k.prefix}…</code> · created {formatDate(k.created_at)} ·{" "}
                    {k.last_used_at ? `last used ${formatDate(k.last_used_at)}` : "never used"}
                  </div>
                </div>
                <button
                  type="button"
                  className="btn danger"
                  aria-label={`Revoke ${k.name}`}
                  onClick={() => void revoke(k)}
                >
                  Revoke
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="card">
        <h2>2. Connect your assistant</h2>
        <div className="dns-field key-field">
          <span className="muted small">MCP</span>
          <code>{url}</code>
          <CopyButton text={url} label="Copy MCP URL" />
        </div>
        <div className="segmented" role="tablist" aria-label="AI assistant">
          {setups.map((s) => (
            <button
              key={s.id}
              type="button"
              role="tab"
              aria-selected={s.id === setup.id}
              className={s.id === setup.id ? "on" : ""}
              onClick={() => setClient(s.id)}
            >
              {s.name}
            </button>
          ))}
        </div>
        <div className="setup-body" role="tabpanel">
          {!created?.key && (
            <div className="alert info small">
              Replace &lt;your API key&gt; with a key, or create one above to fill it in.
            </div>
          )}
          <ol className="setup-steps">
            {setup.steps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
          {setup.install && (
            <a className="btn" href={setup.install.href}>
              {setup.install.label}
            </a>
          )}
          {setup.snippets.map((s) => (
            <CodeBlock key={s.label} label={s.label} text={s.text} />
          ))}
          {setup.note && <p className="muted small">{setup.note}</p>}
        </div>
      </div>

      <div className="card">
        <h2>Try it</h2>
        <p className="muted small">Once connected, ask things like:</p>
        <ul className="setup-steps">
          <li>“What did the accounts I track post about Kubernetes this month?”</li>
          <li>“Start tracking @bsky.app on Bluesky and scan it every hour.”</li>
          <li>“Summarize last week's posts from my most active account.”</li>
        </ul>
        <p className="muted small">
          The assistant uses the same API as this app (
          <a href={`${api.baseUrl}/docs`} target="_blank" rel="noreferrer">
            API docs
          </a>
          ), so it sees exactly what you see on the Tracked tab.
        </p>
      </div>
    </div>
  );
}
