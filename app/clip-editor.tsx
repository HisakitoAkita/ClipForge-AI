"use client";

import { LoaderCircle, Play, Scissors, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ENGINE_URL, jsonRequest } from "./engine-client";

export type ClipEdit = {
  id: string;
  clipId: number;
  start: number;
  end: number;
  status: "queued" | "processing" | "completed" | "failed" | "interrupted";
  stage: string;
  error?: string | null;
};

type Props = {
  jobId: string;
  sourceDuration: number;
  clip: { id: number; start: number; end: number; originalStart?: number; originalEnd?: number };
  edit?: ClipEdit;
  busy: boolean;
  onSave: (start: number, end: number) => Promise<void>;
  onClose: () => void;
};

type SourcePreview = {
  id: string;
  status: ClipEdit["status"];
  stage: string;
  start: number;
  end: number;
  mediaUrl?: string;
  error?: string | null;
};

function editTime(seconds: number) {
  const milliseconds = Math.max(0, Math.round(seconds * 1000));
  const hours = Math.floor(milliseconds / 3600000);
  const minutes = Math.floor(milliseconds / 60000) % 60;
  const secs = Math.floor(milliseconds / 1000) % 60;
  const fraction = milliseconds % 1000;
  return `${hours ? `${hours}:` : ""}${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}${fraction ? `.${String(fraction).padStart(3, "0")}` : ""}`;
}

function readTime(value: string) {
  if (!/^\d+(?::[0-5]?\d){0,2}(?:[.,]\d{1,3})?$/.test(value.trim())) return NaN;
  return value.trim().replace(",", ".").split(":").reduce((seconds, part) => seconds * 60 + Number(part), 0);
}

export default function ClipEditor({ jobId, sourceDuration, clip, edit, busy, onSave, onClose }: Props) {
  const restoreDraft = edit && ["queued", "processing", "failed", "interrupted"].includes(edit.status);
  const [startText, setStartText] = useState(() => editTime(restoreDraft ? edit.start : clip.start));
  const [endText, setEndText] = useState(() => editTime(Math.min(restoreDraft ? edit.end : clip.end, sourceDuration)));
  const [sourceTime, setSourceTime] = useState(clip.start);
  const [error, setError] = useState("");
  const [sourceError, setSourceError] = useState(false);
  const [sourcePreview, setSourcePreview] = useState<SourcePreview | null>(null);
  const [previewError, setPreviewError] = useState("");
  const [preparing, setPreparing] = useState(true);
  const player = useRef<HTMLVideoElement>(null);
  const previewEnd = useRef<number | null>(null);
  const saving = useRef(false);
  const mounted = useRef(false);
  const previewRequest = useRef<AbortController | null>(null);
  const start = readTime(startText);
  const end = readTime(endText);
  const duration = end - start;
  const validation = !Number.isFinite(start) || !Number.isFinite(end)
    ? "Gunakan menit:detik, jam:menit:detik, atau jumlah detik. Contoh: 01:24.500."
    : start < 0 || end > sourceDuration || end <= start
      ? "Waktu akhir harus setelah waktu mulai dan berada di dalam video sumber."
      : Math.round(duration * 1000) < 10000 || Math.round(duration * 1000) > 120000
        ? "Pilih bagian sepanjang 10–120 detik."
        : "";
  const changed = Math.abs(start - clip.start) >= 0.0005 || Math.abs(end - clip.end) >= 0.0005;
  const previewQueued = sourcePreview?.status === "queued" || sourcePreview?.status === "processing";
  const previewPending = preparing || previewQueued;
  const previewId = sourcePreview?.id;
  const canPreview = sourcePreview?.status === "completed" && !sourceError && start >= sourcePreview.start && end <= sourcePreview.end;

  const requestPreview = useCallback((from: number, to: number) => {
    previewRequest.current?.abort();
    const controller = new AbortController();
    previewRequest.current = controller;
    player.current?.pause();
    previewEnd.current = null;
    return jsonRequest<SourcePreview>(`/api/jobs/${jobId}/editor-preview`, {
      method: "POST", body: JSON.stringify({ start: from, end: to }),
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
    });
  }, [jobId]);

  async function reloadPreview() {
    setPreparing(true);
    setPreviewError("");
    try {
      const result = await requestPreview(start, end);
      if (mounted.current) {
        setSourcePreview(result);
        setPreviewError("");
        setSourceError(false);
      }
    } catch (failure) {
      if (mounted.current) setPreviewError(failure instanceof Error ? failure.message : "Preview belum bisa disiapkan. Muat lagi setelah engine aktif.");
    } finally { if (mounted.current) setPreparing(false); }
  }

  useEffect(() => {
    let active = true;
    mounted.current = true;
    requestPreview(clip.start, Math.min(clip.end, sourceDuration)).then((result) => {
      if (active) { setSourcePreview(result); setSourceError(false); }
    }).catch((failure) => {
      if (active) setPreviewError(failure instanceof Error ? failure.message : "Preview belum bisa disiapkan. Muat lagi setelah engine aktif.");
    }).finally(() => { if (active) setPreparing(false); });
    return () => { active = false; mounted.current = false; previewRequest.current?.abort(); };
  }, [requestPreview, clip.start, clip.end, sourceDuration]);

  useEffect(() => {
    if (!previewId || !previewQueued) return;
    let active = true;
    let polling = false;
    const controller = new AbortController();
    async function poll() {
      if (polling) return;
      polling = true;
      try {
        const current = await jsonRequest<{ editorPreview?: SourcePreview }>(`/api/jobs/${jobId}`, { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) });
        const latest = current.editorPreview;
        if (active && latest && latest.id === previewId) {
          setSourcePreview(latest);
          setPreviewError("");
        } else if (active) {
          setSourcePreview(null);
          setPreviewError("Preview telah berubah. Muat kembali bagian yang ingin diperiksa.");
        }
      } catch { if (active) setPreviewError("Koneksi ke engine terputus. Preview akan diperiksa lagi."); }
      finally { polling = false; }
    }
    void poll();
    const timer = window.setInterval(poll, 1500);
    return () => { active = false; controller.abort(); window.clearInterval(timer); };
  }, [jobId, previewId, previewQueued]);

  async function save() {
    if (saving.current || busy || validation || !changed) return;
    saving.current = true;
    setError("");
    player.current?.pause();
    try { await onSave(start, end); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "Perubahan belum bisa dirender. Coba lagi."); }
    finally { saving.current = false; }
  }

  async function preview() {
    if (!player.current || validation || !canPreview || !sourcePreview) return;
    setError("");
    previewEnd.current = end;
    player.current.currentTime = start - sourcePreview.start;
    try { await player.current.play(); }
    catch { setError("Video sumber belum bisa diputar. Periksa koneksi ke engine."); }
  }

  return (
    <section id="clip-editor-panel" className="clip-editor" aria-labelledby="clip-editor-heading">
      <div className="clip-editor-heading">
        <div>
          <h4 id="clip-editor-heading"><Scissors size={15} /> Atur waktu clip</h4>
          <p>Gunakan waktu dari video sumber untuk menentukan bagian yang ingin dipotong.</p>
        </div>
        <button type="button" className="editor-close" onClick={onClose} aria-label="Tutup editor clip"><X size={17} /></button>
      </div>
      <div className="clip-editor-body">
        <div className="editor-source">
          {sourcePreview?.status === "completed" && sourcePreview.mediaUrl ? <video key={sourcePreview.mediaUrl} ref={player} src={`${ENGINE_URL}${sourcePreview.mediaUrl}`} controls playsInline preload="metadata" aria-label="Video sumber untuk menyunting clip" aria-describedby="source-window-help"
            onLoadedMetadata={() => { if (player.current) player.current.currentTime = Math.max(0, Math.min((Number.isFinite(start) ? start : clip.start) - sourcePreview.start, player.current.duration)); }}
            onError={() => setSourceError(true)}
            onTimeUpdate={() => {
              const video = player.current;
              if (!video) return;
              setSourceTime(video.currentTime + sourcePreview.start);
              if (previewEnd.current !== null && video.currentTime + sourcePreview.start >= previewEnd.current) {
                video.pause();
                previewEnd.current = null;
              }
            }} /> : <div className="editor-preview-loading">{previewPending && <LoaderCircle size={21} className="spin" />}<span>{previewPending ? "Menyiapkan video sumber…" : "Preview video sumber belum tersedia."}</span></div>}
          <span>Video sumber · {editTime(sourceTime)} / {editTime(sourceDuration)}</span>
          {sourcePreview?.status === "completed" && <p id="source-window-help" className="editor-help">Bagian preview: {editTime(sourcePreview.start)}–{editTime(sourcePreview.end)}. Waktu di form mengacu ke video sumber.</p>}
          {previewError && <p className="editor-error" role="alert">{previewError}</p>}
          {sourcePreview && ["failed", "interrupted"].includes(sourcePreview.status) && <p className="editor-error" role="alert">{sourcePreview.error}</p>}
          {!previewPending && <button type="button" className="text-button editor-preview-reload" disabled={Boolean(validation)} onClick={reloadPreview}>Muat preview untuk waktu ini</button>}
          {sourceError && <p className="editor-error" role="alert">Video sumber tidak bisa dimuat. Pastikan engine aktif dan file sumber masih tersedia.</p>}
        </div>
        <form className="editor-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
          <div className="editor-time-fields">
            <div className="editor-time-field">
              <label htmlFor="trim-start">Mulai</label>
              <input id="trim-start" type="text" value={startText} onChange={(event) => { setStartText(event.target.value); setError(""); }} disabled={busy} autoComplete="off" spellCheck={false} aria-invalid={Boolean(validation)} aria-describedby="trim-help trim-validation" />
              <button type="button" className="text-button" aria-label="Pakai posisi video sebagai waktu mulai" disabled={busy || sourceError || sourcePreview?.status !== "completed"} onClick={() => { setStartText(editTime(player.current ? player.current.currentTime + sourcePreview!.start : sourceTime)); setError(""); }}>Pakai posisi video</button>
            </div>
            <div className="editor-time-field">
              <label htmlFor="trim-end">Akhir</label>
              <input id="trim-end" type="text" value={endText} onChange={(event) => { setEndText(event.target.value); setError(""); }} disabled={busy} autoComplete="off" spellCheck={false} aria-invalid={Boolean(validation)} aria-describedby="trim-help trim-validation" />
              <button type="button" className="text-button" aria-label="Pakai posisi video sebagai waktu akhir" disabled={busy || sourceError || sourcePreview?.status !== "completed"} onClick={() => { setEndText(editTime(player.current ? player.current.currentTime + sourcePreview!.start : sourceTime)); setError(""); }}>Pakai posisi video</button>
            </div>
          </div>
          <p id="trim-help" className="editor-help">Format menit:detik. Tambahkan .500 untuk setengah detik.</p>
          <p id="trim-validation" className={validation ? "editor-error" : "editor-duration"} aria-live="polite">{validation || `Durasi baru: ${Number(duration.toFixed(3))} detik`}</p>
          {error && <p className="editor-error" role="alert">{error}</p>}
          {edit && ["failed", "interrupted"].includes(edit.status) && !error && <p className="editor-error" role="alert">{edit.error}</p>}
          <div className="editor-actions">
            <button type="button" className="secondary-button" disabled={Boolean(validation) || !canPreview} onClick={preview}><Play size={14} /> Cek potongan</button>
            <button type="submit" className="primary-button" disabled={busy || Boolean(validation) || !changed}>{busy ? <LoaderCircle size={14} className="spin" /> : <Scissors size={14} />}{busy ? edit?.status === "queued" ? "Dalam antrean…" : "Merender…" : "Simpan & render"}</button>
          </div>
          {clip.originalStart !== undefined && clip.originalEnd !== undefined && <button type="button" className="text-button editor-reset" disabled={busy} onClick={() => { setStartText(editTime(clip.originalStart!)); setEndText(editTime(Math.min(clip.originalEnd!, sourceDuration))); setError(""); }}>Kembali ke waktu awal</button>}
          <p className="editor-help">Subtitle mengikuti waktu baru. Preview hasil akan diperbarui setelah render selesai.</p>
        </form>
      </div>
    </section>
  );
}
