"use client";

import { BookOpen, Upload } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Alert, Badge, Card, EmptyState, PageHeader, Skeleton } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { useKnowledgeBases } from "@/features/agents/api";
import { useOrgKey } from "@/features/agents/queries";
import { can, useMe } from "@/features/auth/session";
import { api, ApiError, unwrap } from "@/lib/api/client";

const STATUS_TONE = { indexed: "success", failed: "danger", pending: "neutral", processing: "primary" } as const;
const STATUS_LABEL = { indexed: "Ready", failed: "Failed", pending: "Waiting", processing: "Reading" } as const;

function message(err: unknown): string {
  return err instanceof ApiError ? (err.problem.detail ?? err.problem.title) : "Something went wrong.";
}

export default function KnowledgePage() {
  const { data: me } = useMe();
  const kbs = useKnowledgeBases();
  const qc = useQueryClient();
  const org = useOrgKey();
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const canWrite = can(me, "knowledge.write");

  async function create(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      unwrap(await api.POST("/api/v1/knowledge-bases", { body: { name, description: "" } }));
      setName("");
      await qc.invalidateQueries({ queryKey: [org, "knowledge-bases"] });
    } catch (err) {
      setError(message(err));
    }
  }

  return (
    <div className="space-y-8">
      <PageHeader
        title="Knowledge"
        description="What your agents answer from: menus, price lists, FAQs, policies, your website. If something isn't here, the agent says it doesn't know instead of guessing."
      />
      {error && <Alert>{error}</Alert>}
      {canWrite && (
        <form onSubmit={create} className="flex items-end gap-3 rounded-xl border border-border bg-surface p-4 shadow-card">
          <div className="flex-1">
            <Field label="New knowledge base">
              {(p) => <Input {...p} placeholder="e.g. Menu and FAQs" value={name} required maxLength={100} onChange={(e) => setName(e.target.value)} />}
            </Field>
          </div>
          <Button type="submit">Create</Button>
        </form>
      )}
      {kbs.isLoading && <Skeleton className="h-32" />}
      {kbs.data?.data.length === 0 && (
        <EmptyState
          icon={<BookOpen className="size-6" />}
          title="No knowledge yet"
          body="Create a knowledge base above, then add PDFs, Word files, text or web pages."
        />
      )}
      {kbs.data?.data.map((kb) => <KnowledgeBaseCard key={kb.id} id={kb.id} name={kb.name} canWrite={canWrite} />)}
    </div>
  );
}

function KnowledgeBaseCard({ id, name, canWrite }: { id: string; name: string; canWrite: boolean }) {
  const org = useOrgKey();
  const qc = useQueryClient();
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const key = [org, "knowledge-bases", id, "documents"];
  const docs = useQuery({
    queryKey: key,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/knowledge-bases/{kb_id}/documents", {
          params: { path: { kb_id: id }, query: { limit: 100 } },
        }),
      ),
    // Keep checking while something is still being read.
    refetchInterval: (q) =>
      q.state.data?.data.some((d) => d.status === "pending" || d.status === "processing") ? 2000 : false,
  });

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await qc.invalidateQueries({ queryKey: key });
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function upload(files: FileList | null) {
    if (!files?.length) return;
    for (const file of Array.from(files)) {
      await run(async () => {
        const form = new FormData();
        form.append("file", file);
        const res = await fetch(`/api/v1/knowledge-bases/${id}/documents`, {
          method: "POST",
          body: form,
          credentials: "include",
          headers: { "x-csrf-token": csrfToken() },
        });
        if (!res.ok) {
          const problem = await res.json().catch(() => ({}));
          // Far too large: the connection is closed before the API's own answer arrives.
          const failed = file.size > 10 * 1024 ** 2 ? `${file.name} is too large.` : "Upload failed.";
          throw new ApiError(res.status, { code: problem.code ?? "error", title: problem.title ?? failed, detail: problem.detail });
        }
      });
    }
  }

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-display text-lg font-semibold">{name}</h2>
        {canWrite && (
          <label className="inline-flex h-10 cursor-pointer items-center gap-2 rounded-lg bg-primary px-4 text-sm font-medium text-primary-fg shadow-sm focus-within:ring-2 focus-within:ring-ring hover:bg-primary-strong">
            <Upload className="size-4" aria-hidden /> Upload files
            <input
              type="file"
              className="sr-only"
              multiple
              accept=".pdf,.docx,.txt,.md,.csv,.html,.htm"
              onChange={(e) => upload(e.target.files)}
            />
          </label>
        )}
      </div>
      {error && <Alert>{error}</Alert>}
      {canWrite && (
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            run(async () => {
              unwrap(await api.POST("/api/v1/knowledge-bases/{kb_id}/documents/url", { params: { path: { kb_id: id } }, body: { url } }));
              setUrl("");
            });
          }}
        >
          <Input aria-label="Web page address" placeholder="https://your-website.in/menu" value={url} onChange={(e) => setUrl(e.target.value)} />
          <Button type="submit" variant="secondary" loading={busy} disabled={!url}>
            Add page
          </Button>
        </form>
      )}
      {docs.data?.data.length ? (
        <ul className="divide-y divide-border text-sm">
          {docs.data.data.map((d) => (
            <li key={d.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <span className="min-w-0">
                <span className="block truncate font-medium">{d.title}</span>
                <span className="text-muted">
                  {d.status === "indexed" ? `${d.chunk_count} passages` : d.error ?? ""}
                  {d.flagged_chunks > 0 && ` · ${d.flagged_chunks} held back (looked like instructions to an AI)`}
                </span>
              </span>
              <Badge tone={STATUS_TONE[d.status as keyof typeof STATUS_TONE] ?? "neutral"}>
                {STATUS_LABEL[d.status as keyof typeof STATUS_LABEL] ?? d.status}
              </Badge>
            </li>
          ))}
        </ul>
      ) : (
        !docs.isLoading && <p className="text-sm text-muted">No documents yet.</p>
      )}
    </Card>
  );
}

function csrfToken(): string {
  const raw = document.cookie.split("; ").find((c) => c.startsWith("vp_csrf="));
  return raw ? decodeURIComponent(raw.slice("vp_csrf=".length)) : "";
}
