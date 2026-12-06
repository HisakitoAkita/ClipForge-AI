"use client";

import {
  ArrowDownToLine, ArrowRight, Captions, Check, ChevronDown, ChevronRight,
  CalendarClock, CircleAlert, Clock3, ExternalLink, Film, History, Link2, LoaderCircle,
  LockKeyhole, Monitor, Plus, RefreshCw, Scissors, Settings2,
  ShieldCheck, SlidersHorizontal, Video, X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import ClipEditor, { type ClipEdit } from "./clip-editor";
import { ENGINE_URL, jsonRequest } from "./engine-client";
import ClipPublisher, { PublishingWorkspace, type Watermark } from "./publishing";

const OUTPUT_KEY = "clipforge-v2-output";
const ACTIVE_JOB_KEY = "clipforge-active-job";

type ProviderKind = "nine_router" | "ollama" | "openai_compatible";
type ProviderConfig = {
  provider: ProviderKind;
  baseUrl: string;
  model: string;
  timeoutSeconds: number;
  maxAttempts: number;
  status: "untested" | "connected" | "failed";
  hasApiKey?: boolean;
};
type ProviderDraft = ProviderConfig & { apiKey: string };
type EngineHealth = {
  ok: boolean;
  version: string;
  dependencies: Record<string, boolean>;
  provider: ProviderConfig;
};
type RenderOptions = {
  ratio: string;
  resolution: string;
  frameMode: string;
  margin: number;
  captions: boolean;
  watermark?: Watermark;
};
type Clip = {
  id: number;
  label: string;
  title: string;
  hook: string;
  transcript?: string;
  duration: number;
  start: number;
  end: number;
  score: number | null;
  edited?: boolean;
  originalStart?: number;
  originalEnd?: number;
  reason: string;
  mediaUrl?: string | null;
  subtitleUrl?: string | null;
};
type Job = {
  id: string;
  status: "queued" | "processing" | "completed" | "failed" | "interrupted";
  progress: number;
  stage: string;
  createdAt?: string;
  error?: string | null;
  clips?: Clip[];
  clipEdit?: ClipEdit;
  metadata?: {
    sourceTitle?: string;
    sourceAuthor?: string;
    sourceUrl?: string;
    sourceMediaUrl?: string;
    editAvailable?: boolean;
    editUnavailableReason?: string;
    focus?: string;
    selection?: { clipCount: number; minDuration: number; maxDuration: number };
    duration?: number;
    language?: string;
    model?: string;
    providerStatus?: string;
    fallbackReason?: string;
    render?: RenderOptions;
  };
};

const providerDefaults: Record<ProviderKind, Pick<ProviderConfig, "baseUrl" | "model">> = {
  nine_router: { baseUrl: "http://127.0.0.1:20128/v1", model: "kr/claude-sonnet-4.5" },
  ollama: { baseUrl: "http://127.0.0.1:11434", model: "qwen3:8b" },
  openai_compatible: { baseUrl: "https://api.openai.com/v1", model: "gpt-4.1-mini" },
};
const defaultProvider: ProviderConfig = {
  provider: "nine_router", ...providerDefaults.nine_router,
  timeoutSeconds: 120, maxAttempts: 1, status: "untested", hasApiKey: false,
};
const defaultOutput: RenderOptions = {
  ratio: "9:16", resolution: "1080p", frameMode: "Blur BG", margin: 8, captions: true,
  watermark: { enabled: false, text: "", style: "moving" },
};
const durationOptions = [
  { value: "15-30", label: "15–30 detik", min: 15, max: 30 },
  { value: "30-60", label: "30–60 detik", min: 30, max: 60 },
  { value: "60-90", label: "60–90 detik", min: 60, max: 90 },
];
const sampleClips: Clip[] = [
  { id: 1, label: "Clip 01", title: "Validasi ide sebelum membangun produk", hook: "Kalau belum ada yang mau bayar, jangan percaya pujian mereka.", transcript: "Kalau belum ada yang mau bayar, jangan percaya pujian mereka. Coba tawarkan solusi sebelum bikin semuanya. Kami jual akses awal ke sepuluh pelanggan. Tujuh orang langsung bayar di hari yang sama. Dari situ kami tahu masalahnya memang perlu diselesaikan.", start: 128, end: 170, duration: 42, score: 84, reason: "Ada pertanyaan yang jelas, contoh konkret, dan kesimpulan dalam satu bagian." },
  { id: 2, label: "Clip 02", title: "Kenapa distribusi perlu dipikirkan sejak awal", hook: "Produk bagus tetap perlu jalan menuju pembeli.", transcript: "Produk bagus tetap perlu jalan menuju pembeli. Kalau kita hanya membangun, siapa yang tahu produk ini ada? Mulai dari orang yang sudah punya masalah itu, lalu cari tempat mereka berkumpul. Percakapan dengan mereka membantu kita menentukan apa yang perlu dibuat.", start: 605, end: 641, duration: 36, score: 79, reason: "Satu topik dengan penjelasan yang dapat dipahami tanpa menonton video lengkap." },
  { id: 3, label: "Clip 03", title: "Bedakan pujian dengan permintaan nyata", hook: "Komentar bagus belum tentu berarti orang butuh produknya.", transcript: "Komentar bagus belum tentu berarti orang butuh produknya. Tanyakan apa yang mereka pakai sekarang, seberapa sering masalah itu muncul, dan apa yang sudah mereka coba. Jawaban itu lebih berguna daripada sekadar bertanya apakah idenya menarik.", start: 1783, end: 1816, duration: 33, score: 76, reason: "Contoh pertanyaan praktis dan akhir ucapan yang utuh." },
];

function providerLabel(kind: ProviderKind) {
  return kind === "nine_router" ? "9Router" : kind === "ollama" ? "Ollama" : "OpenAI-compatible";
}
function formatTime(seconds: number) {
  const safe = Math.max(0, Math.floor(seconds || 0));
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const rest = String(safe % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${String(minutes).padStart(2, "0")}:${rest}`;
}
function jobLabel(status: Job["status"]) {
  return { queued: "Dalam antrean", processing: "Sedang diproses", completed: "Selesai", failed: "Gagal", interrupted: "Terhenti" }[status];
}
function pending(job: Job | null) {
  return job?.status === "queued" || job?.status === "processing";
}
export default function Home() {
  const [engine, setEngine] = useState<EngineHealth | null>(null);
  const [engineChecked, setEngineChecked] = useState(false);
  const [provider, setProvider] = useState(defaultProvider);
  const [providerDraft, setProviderDraft] = useState<ProviderDraft>({ ...defaultProvider, apiKey: "" });
  const [providerOpen, setProviderOpen] = useState(false);
  const [providerBusy, setProviderBusy] = useState<"test" | "save" | null>(null);
  const [providerNotice, setProviderNotice] = useState<{ type: "ok" | "error"; text: string } | null>(null);
  const [view, setView] = useState<"create" | "history" | "publish">("create");
  const [sourceUrl, setSourceUrl] = useState("");
  const [focus, setFocus] = useState("");
  const [submittedUrl, setSubmittedUrl] = useState("");
  const [clips, setClips] = useState<Clip[]>([]);
  const [selectedId, setSelectedId] = useState(1);
  const [sampleMode, setSampleMode] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [jobError, setJobError] = useState("");
  const [monitorError, setMonitorError] = useState("");
  const [historyError, setHistoryError] = useState("");
  const [historyBusy, setHistoryBusy] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [output, setOutput] = useState(defaultOutput);
  const [clipCount, setClipCount] = useState(4);
  const [durationRange, setDurationRange] = useState("30-60");
  const [sort, setSort] = useState("time");
  const [detailTab, setDetailTab] = useState<"transcript" | "notes">("transcript");
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [downloadError, setDownloadError] = useState("");
  const [mediaError, setMediaError] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [publisherOpen, setPublisherOpen] = useState(false);
  const [editSubmitting, setEditSubmitting] = useState(false);
  const [toast, setToast] = useState("");
  const [setupOpen, setSetupOpen] = useState(false);
  const providerDialog = useRef<HTMLDialogElement>(null);
  const sourceInput = useRef<HTMLInputElement>(null);
  const submitLock = useRef(false);
  const editLock = useRef(false);
  const savedOutputLoaded = useRef(false);

  const selectedClip = clips.find((clip) => clip.id === selectedId) ?? clips[0];
  const orderedClips = useMemo(() => [...clips].sort((a, b) => sort === "score" ? (b.score ?? -1) - (a.score ?? -1) : a.start - b.start), [clips, sort]);
  const isProcessing = pending(job) || submitting;
  const editPending = job?.clipEdit?.status === "queued" || job?.clipEdit?.status === "processing";
  const workflowBusy = isProcessing || editSubmitting || editPending;
  const missingDependencies = engine ? [
    ["ffmpeg", "FFmpeg"], ["ffprobe", "FFprobe"], ["ytDlp", "yt-dlp"], ["fasterWhisper", "Whisper"],
  ].filter(([key]) => !engine.dependencies[key]).map(([, label]) => label) : [];
  const renderOutput = job?.metadata?.render ?? defaultOutput;
  const sourceDuration = sampleMode ? 2304 : job?.metadata?.duration;
  const sourceTitle = sampleMode ? "Membangun produk dari masalah nyata" : job?.metadata?.sourceTitle || "Video dari link kamu";
  const resultSourceUrl = job?.metadata?.sourceUrl || submittedUrl;
  const jobId = job?.id;
  const jobPending = pending(job) || editPending;

  useEffect(() => {
    let active = true;
    let restored = false;
    let refreshing = false;
    async function refresh() {
      if (refreshing) return;
      refreshing = true;
      try {
        const health = await jsonRequest<EngineHealth>("/api/health");
        if (!active) return;
        setEngine(health);
        setProvider(health.provider);
        if (!restored) {
          restored = true;
          const savedId = window.localStorage.getItem(ACTIVE_JOB_KEY);
          if (savedId) {
            const saved = await jsonRequest<Job>(`/api/jobs/${savedId}`).catch(() => null);
            if (active && saved) {
              setJob(saved);
              setClips(saved.status === "completed" ? saved.clips ?? [] : []);
              setSourceUrl(saved.metadata?.sourceUrl ?? "");
              setFocus(saved.metadata?.focus ?? "");
              if (saved.metadata?.render) {
                const profile = saved.metadata.render;
                setOutput({ ...profile, frameMode: profile.frameMode === "Auto face" ? "Fit" : profile.frameMode });
              }
              if (saved.metadata?.selection) {
                const selection = saved.metadata.selection;
                setClipCount(selection.clipCount);
                setDurationRange(`${selection.minDuration}-${selection.maxDuration}`);
              }
              setSubmittedUrl(saved.metadata?.sourceUrl ?? "");
              if (saved.error) setJobError(saved.error);
            }
          }
        }
      } catch {
        if (active) setEngine(null);
      } finally {
        refreshing = false;
        if (active) setEngineChecked(true);
      }
    }
    void refresh();
    const timer = window.setInterval(refresh, 8000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);

  useEffect(() => {
    const saved = window.localStorage.getItem(OUTPUT_KEY);
    if (saved && !savedOutputLoaded.current) {
      try {
        const parsed = JSON.parse(saved) as RenderOptions;
        if (["9:16", "1:1", "16:9"].includes(parsed.ratio) && ["1080p", "720p"].includes(parsed.resolution)) {
          queueMicrotask(() => setOutput({
            ratio: parsed.ratio, resolution: parsed.resolution,
            frameMode: ["Fill", "Fit", "Blur BG"].includes(parsed.frameMode) ? parsed.frameMode : "Fit",
            margin: Math.max(0, Math.min(20, Number(parsed.margin) || 0)),
            captions: typeof parsed.captions === "boolean" ? parsed.captions : true,
            watermark: parsed.watermark && typeof parsed.watermark.text === "string" && ["moving", "corner"].includes(parsed.watermark.style) ? parsed.watermark : defaultOutput.watermark,
          }));
        }
      } catch { window.localStorage.removeItem(OUTPUT_KEY); }
    }
    savedOutputLoaded.current = true;
  }, []);

  useEffect(() => {
    if (!jobId || !jobPending) return;
    let active = true;
    let polling = false;
    const controller = new AbortController();
    async function poll() {
      if (polling) return;
      polling = true;
      try {
        const current = await jsonRequest<Job>(`/api/jobs/${jobId}`, { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) });
        if (!active) return;
        setJob(current);
        setMonitorError("");
        if (current.status === "completed") {
          setClips(current.clips ?? []);
          setSelectedId((previous) => current.clipEdit && current.clips?.some((clip) => clip.id === previous) ? previous : current.clips?.[0]?.id ?? 1);
          setSampleMode(false);
          setJobError(current.clips?.length ? "" : "Proses selesai tanpa clip. Coba video atau durasi lain.");
          if (current.clipEdit?.status === "completed") {
            setEditOpen(false);
            setMediaError(false);
            setDownloadError("");
            setToast("Waktu clip diperbarui. Preview dan subtitle sudah mengikuti hasil baru.");
          }
        } else if (current.status === "failed" || current.status === "interrupted") {
          setJobError(current.error || "Proses berhenti sebelum clip selesai dibuat.");
        }
      } catch {
        if (active) setMonitorError("Koneksi ke engine terputus. Status akan diperiksa lagi; proses belum dinyatakan gagal.");
      } finally { polling = false; }
    }
    void poll();
    const timer = window.setInterval(poll, 2000);
    return () => { active = false; controller.abort(); window.clearInterval(timer); };
  }, [jobId, jobPending]);

  useEffect(() => {
    if (!providerOpen) return;
    const dialog = providerDialog.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, [providerOpen]);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(""), 3500);
    return () => window.clearTimeout(timer);
  }, [toast]);

  function openProviderSettings() {
    setProviderDraft({ ...provider, apiKey: "" });
    setProviderNotice(null);
    setProviderOpen(true);
  }
  function chooseProvider(kind: ProviderKind) {
    setProviderDraft({ ...providerDraft, provider: kind, ...providerDefaults[kind], apiKey: "", status: "untested" });
    setProviderNotice(null);
  }
  async function testProviderConnection() {
    setProviderBusy("test");
    setProviderNotice(null);
    try {
      const result = await jsonRequest<{ latencyMs: number; modelCount: number }>("/api/provider/test", {
        method: "POST", body: JSON.stringify(providerDraft), signal: AbortSignal.timeout((providerDraft.timeoutSeconds + 5) * 1000),
      });
      setProviderNotice({ type: "ok", text: `Terhubung dalam ${result.latencyMs} ms. ${result.modelCount} model tersedia.` });
    } catch (error) {
      setProviderNotice({ type: "error", text: error instanceof Error ? error.message : "Tes koneksi gagal." });
    } finally { setProviderBusy(null); }
  }
  async function saveProviderSettings() {
    setProviderBusy("save");
    setProviderNotice(null);
    try {
      const saved = await jsonRequest<ProviderConfig>("/api/provider", { method: "POST", body: JSON.stringify(providerDraft) });
      setProvider(saved);
      setProviderDraft({ ...saved, apiKey: "" });
      setProviderNotice({ type: "ok", text: "Pengaturan AI tersimpan." });
    } catch (error) {
      setProviderNotice({ type: "error", text: error instanceof Error ? error.message : "Pengaturan belum bisa disimpan." });
    } finally { setProviderBusy(null); }
  }
  async function startClipping() {
    if (submitLock.current || workflowBusy) return;
    setJobError("");
    let parsed: URL;
    try {
      parsed = new URL(sourceUrl.trim());
      if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password) throw new Error();
    } catch {
      setJobError("Masukkan link video lengkap, diawali https:// atau http://.");
      sourceInput.current?.focus();
      return;
    }
    if (!engine || missingDependencies.length) {
      setSetupOpen(true);
      setJobError(!engine ? "Engine belum aktif. Buka START-WINDOWS.bat di folder ClipForge, lalu coba lagi." : `Lengkapi ${missingDependencies.join(", ")} sebelum membuat clip.`);
      return;
    }
    submitLock.current = true;
    setSubmitting(true);
    try {
      const [minDuration, maxDuration] = durationRange.split("-").map(Number);
      const created = await jsonRequest<Pick<Job, "id" | "status" | "progress">>("/api/jobs", {
        method: "POST", body: JSON.stringify({ sourceUrl: parsed.toString(), focus: focus.trim(), clipCount, minDuration, maxDuration, ...output }),
      });
      setClips([]);
      setEditOpen(false);
      setSampleMode(false);
      setSubmittedUrl(parsed.toString());
      setMonitorError("");
      setDownloadError("");
      setJob({ ...created, stage: "Menunggu giliran proses", metadata: { sourceUrl: parsed.toString(), focus: focus.trim(), selection: { clipCount, minDuration, maxDuration }, render: { ...output } } });
      window.localStorage.setItem(ACTIVE_JOB_KEY, created.id);
    } catch (error) {
      setJobError(error instanceof Error ? error.message : "Video belum bisa diproses. Periksa koneksi ke engine.");
    } finally { submitLock.current = false; setSubmitting(false); }
  }
  function showSample() {
    if (workflowBusy) return;
    setClips(sampleClips);
    setSelectedId(1);
    setSampleMode(true);
    setJob(null);
    setJobError("");
    setDownloadError("");
    setMediaError(false);
    setEditOpen(false);
    setView("create");
    window.localStorage.removeItem(ACTIVE_JOB_KEY);
  }
  function newProject() {
    setView("create");
    if (workflowBusy) return;
    setClips([]);
    setJob(null);
    setSourceUrl("");
    setFocus("");
    setSampleMode(false);
    setJobError("");
    setDownloadError("");
    setEditOpen(false);
    window.localStorage.removeItem(ACTIVE_JOB_KEY);
    sourceInput.current?.focus();
  }
  async function refreshHistory() {
    setHistoryBusy(true);
    setHistoryError("");
    try {
      const result = await jsonRequest<{ jobs: Job[] }>("/api/jobs");
      setJobs(result.jobs);
    } catch { setHistoryError("Riwayat belum bisa dibaca. Pastikan engine lokal aktif."); }
    finally { setHistoryBusy(false); }
  }
  function openJob(saved: Job) {
    if (workflowBusy) return;
    setJob(saved);
    setClips(saved.status === "completed" ? saved.clips ?? [] : []);
    setSelectedId(saved.clips?.[0]?.id ?? 1);
    setSampleMode(false);
    setSourceUrl(saved.metadata?.sourceUrl ?? "");
    setFocus(saved.metadata?.focus ?? "");
    if (saved.metadata?.render) {
      const profile = saved.metadata.render;
      setOutput({ ...profile, frameMode: profile.frameMode === "Auto face" ? "Fit" : profile.frameMode });
    }
    if (saved.metadata?.selection) {
      const selection = saved.metadata.selection;
      setClipCount(selection.clipCount);
      setDurationRange(`${selection.minDuration}-${selection.maxDuration}`);
    }
    setSubmittedUrl(saved.metadata?.sourceUrl ?? "");
    setJobError(saved.error ?? "");
    setDownloadError("");
    setMediaError(false);
    setEditOpen(false);
    setView("create");
    window.localStorage.setItem(ACTIVE_JOB_KEY, saved.id);
  }
  async function saveClipTimes(start: number, end: number) {
    if (editLock.current || workflowBusy || !job || !selectedClip) return;
    editLock.current = true;
    setEditSubmitting(true);
    try {
      const updated = await jsonRequest<Job>(`/api/jobs/${job.id}/clips/${selectedClip.id}/trim`, {
        method: "POST", body: JSON.stringify({ start, end }),
      });
      setJob(updated);
      setMonitorError("");
    } catch (failure) {
      // A lost response can leave an accepted render running. Read its state
      // before allowing a retry; never submit another render automatically.
      const current = await jsonRequest<Job>(`/api/jobs/${job.id}`).catch(() => null);
      if (current?.clipEdit && current.clipEdit.id !== job.clipEdit?.id && current.clipEdit.clipId === selectedClip.id && Math.abs(current.clipEdit.start - start) < 0.0005 && Math.abs(current.clipEdit.end - end) < 0.0005) {
        setJob(current);
        setClips(current.clips ?? []);
        setMonitorError("");
        if (current.clipEdit.status === "completed") {
          setEditOpen(false);
          setMediaError(false);
          setDownloadError("");
          setToast("Perubahan clip tersimpan.");
        }
      } else { throw failure; }
    } finally { editLock.current = false; setEditSubmitting(false); }
  }
  async function downloadFile(path: string, filename: string) {
    if (downloadBusy) return;
    setDownloadBusy(true);
    setDownloadError("");
    try {
      const response = await fetch(`${ENGINE_URL}${path}`, { headers: { Range: "bytes=0-0" }, signal: AbortSignal.timeout(15000) });
      if (!response.ok) throw new Error("File belum bisa diunduh. Pastikan engine masih aktif dan file tersedia.");
      await response.body?.cancel();
      const anchor = document.createElement("a");
      anchor.href = `${ENGINE_URL}${path}?download=1`;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
    } catch (error) { setDownloadError(error instanceof Error ? error.message : "Unduhan gagal. Periksa koneksi ke engine."); }
    finally { setDownloadBusy(false); }
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <button className="brand" type="button" onClick={newProject} aria-label="ClipForge, beranda">
          <span className="brand-mark">
            <Scissors size={21} />
          </span>
          <span>clipforge<span className="brand-period">.</span></span>
        </button>
        <span className="workspace-label">Ruang kerja</span>
        <nav aria-label="Navigasi utama">
          <button type="button" className={view === "create" ? "nav-item is-active" : "nav-item"} onClick={() => setView("create")}><Scissors size={17} /> Buat clip <span className="nav-indicator" /></button>
          <button type="button" className={view === "history" ? "nav-item is-active" : "nav-item"} onClick={() => { setView("history"); void refreshHistory(); }}><History size={17} /> Riwayat proses</button>
          <button type="button" className={view === "publish" ? "nav-item is-active" : "nav-item"} onClick={() => setView("publish")}><CalendarClock size={17} /> Posting & akun</button>
          <button type="button" className="nav-item" onClick={openProviderSettings}><Settings2 size={17} /> Pengaturan AI</button>
        </nav>
        <div className="sidebar-note">
          <Film size={20} />
          <strong>Dari video ke clip pendek</strong>
          <p>Pilih momen dari ucapan asli, lalu periksa hasilnya sebelum dibagikan.</p>
        </div>
        <div className="sidebar-bottom">
          <span className="local-icon">
            <Monitor size={16} />
          </span>
          <div>
            <strong>Workspace lokal</strong>
            <span>File tersimpan di perangkat</span>
          </div>
          <span className="version">2.0</span>
        </div>
      </aside>

      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumb">Ruang kerja <ChevronRight size={13} /><strong>
              {view === "create" ? "Buat clip" : view === "publish" ? "Posting & akun" : "Riwayat proses"}
            </strong></div>
          <button type="button" className={`engine-pill ${engine && !missingDependencies.length ? "is-online" : ""}`} onClick={() => setSetupOpen((value) => !value)}>
            <span className="status-dot" />
            {!engineChecked ? "Memeriksa engine" : !engine ? "Engine belum aktif" : missingDependencies.length ? "Engine perlu disiapkan" : "Engine siap"}
            <ChevronDown size={13} />
          </button>
        </header>
        <main className="main-content">
          {setupOpen && <section className="setup-banner" aria-label="Status engine">
            <div>
              <strong>
                {engine ? "Persiapan engine" : "Aktifkan engine lokal"}
              </strong>
              <p>
                {engine ? missingDependencies.length ? `Belum tersedia: ${missingDependencies.join(", ")}.` : "Engine siap mengambil, membaca, dan memotong video." : "Buka START-WINDOWS.bat di folder ClipForge. Biarkan jendela engine tetap terbuka saat memproses video."}
              </p>
              <p className="setup-address">
                {ENGINE_URL}
              </p>
              {engine && (!engine.dependencies.ffmpeg || !engine.dependencies.ffprobe) && <p>Untuk Windows, jalankan <code>.\scripts\install-ffmpeg.ps1</code> di PowerShell dari folder project, lalu restart engine.</p>}
            </div>
            <button type="button" className="icon-button" onClick={() => setSetupOpen(false)} aria-label="Tutup status engine">
              <X size={17} />
            </button>
          </section>}

          <div className="page-heading">
            <div>
              <span className="page-kicker">CLIPFORGE STUDIO</span>
              <h1>
                {view === "create" ? "Buat clip dari video." : view === "publish" ? "Posting & akun" : "Riwayat proses"}
              </h1>
              <p>
                {view === "create" ? "Mulai dari link video. Pilih momen, tinjau hasilnya, lalu unduh atau jadwalkan posting." : view === "publish" ? "Hubungkan akun YouTube dan TikTok, lalu pantau pengiriman clip." : "Buka kembali video dan clip yang sudah kamu proses di perangkat ini."}
              </p>
            </div>
            {view === "create" ? <button type="button" className="text-button sample-button" disabled={workflowBusy} onClick={showSample}>Lihat contoh hasil <ArrowRight size={15} /></button> : <button type="button" className="secondary-button" disabled={workflowBusy} onClick={newProject}><Plus size={16} /> Buat clip baru</button>}
          </div>

          {view === "publish" ? <PublishingWorkspace onOpenClip={(jobId, clipId) => { void jsonRequest<Job>(`/api/jobs/${jobId}`).then(next => { openJob(next); setSelectedId(clipId); setPublisherOpen(true); }).catch(error => setToast(error instanceof Error ? error.message : "Clip belum bisa dibuka.")); }} /> : view === "history" ? (
          <section className="history-panel">
            <div className="section-heading">
              <h2>Video yang diproses</h2>
              <button type="button" className="text-button" onClick={refreshHistory} disabled={historyBusy}><RefreshCw size={14} className={historyBusy ? "spin" : ""} /> Muat ulang</button>
            </div>
            {historyError && <div className="inline-error" role="alert">
              <CircleAlert size={16} />
              {historyError}
            </div>}
            {!jobs.length ? <div className="history-empty">
              <History size={28} />
              <h3>
                {historyBusy ? "Membaca riwayat…" : "Belum ada video di riwayat"}
              </h3>
              <p>Hasil proses tersimpan di sini setelah kamu membuat clip.</p>
            </div> : <div className="history-list">
              {jobs.map((saved) => <button type="button" key={saved.id} className="history-row" onClick={() => openJob(saved)} disabled={workflowBusy}>
                <span className="history-icon">
                  <Film size={20} />
                </span>
                <span className="history-copy">
                  <strong>
                    {saved.metadata?.sourceTitle || "Video sumber"}
                  </strong>
                  <small>{saved.createdAt ? new Date(saved.createdAt).toLocaleString("id-ID") : saved.id.slice(0, 8)} · {saved.clips?.length ?? 0} clip</small>
                </span>
                <span className={`job-badge ${saved.status}`}>
                  {jobLabel(saved.status)}
                </span>
                <ChevronRight size={16} />
              </button>)}
            </div>}
          </section>
          ) : (
          <>
            <ol className="workflow" aria-label="Langkah pembuatan clip">
              <li className="is-current"><span>
                  {job || sampleMode ? <Check size={13} /> : "1"}
                </span>Sumber & pengaturan</li>
              <li className={job || sampleMode ? "is-current" : ""}><span>
                  {clips.length ? <Check size={13} /> : "2"}
                </span>Proses video</li>
              <li className={clips.length ? "is-current" : ""}><span>3</span>Tinjau & unduh</li>
            </ol>

            <form className="source-card" onSubmit={(event) => { event.preventDefault(); void startClipping(); }} noValidate>
              <div className="source-fields">
                <div className="source-heading">
                  <span className="section-icon">
                    <Link2 size={19} />
                  </span>
                  <div>
                    <h2>Mulai dari video kamu</h2>
                    <p>Tempel link video yang ingin dipotong.</p>
                  </div>
                </div>
                <label htmlFor="source-url">Link video</label>
                <div className="url-input">
                  <Link2 size={17} />
                  <input ref={sourceInput} id="source-url" type="url" inputMode="url" value={sourceUrl} disabled={workflowBusy} onChange={(event) => { setSourceUrl(event.target.value); setJobError(""); }} placeholder="https://www.youtube.com/watch?v=…" spellCheck={false} autoComplete="off" aria-describedby="source-help" />
                </div>
                <p id="source-help" className="field-help">YouTube, TikTok, Vimeo, atau link video langsung.</p>
                <div className="focus-field">
                  <label htmlFor="clip-focus">Kata kunci topik <span>(opsional)</span></label>
                  <input id="clip-focus" type="text" value={focus} onChange={(event) => setFocus(event.target.value)} disabled={workflowBusy} maxLength={160} placeholder="Contoh: modal usaha, cari pelanggan" aria-describedby="focus-help" />
                  <p id="focus-help" className="field-help">Cari ucapan yang memuat kata ini. Pisahkan topik dengan koma, atau kosongkan untuk semua topik.</p>
                </div>
                <div className="source-footnote"><ShieldCheck size={13} /> Gunakan video yang boleh kamu olah.</div>
              </div>
              <div className="source-settings">
                <div className="setting-grid">
                  <div>
                    <label htmlFor="clip-count">Maksimal clip</label>
                    <div className="select-wrap">
                      <select id="clip-count" value={clipCount} onChange={(event) => setClipCount(Number(event.target.value))} disabled={workflowBusy}>
                        {Array.from({ length: 12 }, (_, index) => index + 1).map((count) => <option key={count} value={count}>{count} clip</option>)}
                      </select>
                      <ChevronDown size={14} />
                    </div>
                  </div>
                  <div>
                    <label htmlFor="clip-duration">Durasi per clip</label>
                    <div className="select-wrap">
                      <select id="clip-duration" value={durationRange} onChange={(event) => setDurationRange(event.target.value)} disabled={workflowBusy}>
                        {!durationOptions.some((option) => option.value === durationRange) && <option value={durationRange}>{durationRange.replace("-", "–")} detik</option>}
                        {durationOptions.map((option) => <option key={option.value} value={option.value}>
                          {option.label}
                        </option>)}
                      </select>
                      <ChevronDown size={14} />
                    </div>
                  </div>
                </div>
                <label>Format video</label>
                <div className="ratio-options" role="group" aria-label="Format video">
                  {[{ value: "9:16", name: "Vertikal", className: "portrait" }, { value: "1:1", name: "Persegi", className: "square" }, { value: "16:9", name: "Lanskap", className: "landscape" }].map((item) => <button type="button" key={item.value} aria-pressed={output.ratio === item.value} className={output.ratio === item.value ? "ratio-option is-selected" : "ratio-option"} onClick={() => setOutput({ ...output, ratio: item.value })} disabled={workflowBusy}>
                    <span className={`ratio-shape ${item.className}`} />
                    <strong>
                      {item.value}
                    </strong>
                    <small>
                      {item.name}
                    </small>
                  </button>)}
                </div>
                <button type="submit" className="primary-button create-button" disabled={workflowBusy}>
                  {workflowBusy ? <LoaderCircle size={17} className="spin" /> : <Scissors size={17} />}
                  {isProcessing ? "Video sedang diproses…" : editPending || editSubmitting ? "Perubahan sedang dirender…" : "Buat clip"}
                  {!workflowBusy && <ArrowRight size={16} />}
                </button>
                <p className="settings-help">Jumlah hasil mengikuti momen yang tersedia di video.</p>
              </div>
              <details className="advanced-settings">
                <summary><SlidersHorizontal size={15} /> Pengaturan video & subtitle <ChevronDown size={14} /></summary>
                <fieldset disabled={workflowBusy}>
                  <div>
                    <label htmlFor="framing">Tampilan video</label>
                    <div className="select-wrap">
                      <select id="framing" value={output.frameMode} onChange={(event) => setOutput({ ...output, frameMode: event.target.value })}>
                        <option value="Blur BG">Video utuh, latar blur</option>
                        <option value="Fit">Video utuh, tepi hitam</option>
                        <option value="Fill">Isi frame, potong tengah</option>
                      </select>
                      <ChevronDown size={14} />
                    </div>
                    <small>
                      {output.frameMode === "Fill" ? "Sisi video dapat terpotong. Periksa posisi subjek pada hasil." : "Seluruh gambar tetap terlihat di format yang dipilih."}
                    </small>
                  </div>
                  <div>
                    <label htmlFor="resolution">Resolusi</label>
                    <div className="select-wrap">
                      <select id="resolution" value={output.resolution} onChange={(event) => setOutput({ ...output, resolution: event.target.value })}>
                        <option>1080p</option>
                        <option>720p</option>
                      </select>
                      <ChevronDown size={14} />
                    </div>
                    <small>MP4 · H.264 / AAC</small>
                  </div>
                  <div>
                    <label htmlFor="margin">Jarak tepi: {output.margin}%</label>
                    <input id="margin" type="range" min="0" max="20" value={output.margin} onChange={(event) => setOutput({ ...output, margin: Number(event.target.value) })} disabled={output.frameMode === "Fill"} />
                    <small>Untuk tampilan video utuh.</small>
                  </div>
                  <div className="caption-setting">
                    <label className="checkbox-label"><input type="checkbox" checked={output.captions} onChange={(event) => setOutput({ ...output, captions: event.target.checked })} /><Captions size={16} /> Tambahkan subtitle</label>
                    <small>Ucapan asli, tertanam pada video.</small>
                    <button type="button" className="text-button" onClick={() => { window.localStorage.setItem(OUTPUT_KEY, JSON.stringify(output)); setToast("Pengaturan video disimpan untuk proses berikutnya."); }}>Simpan pengaturan <Check size={13} /></button>
                  </div>
                  <div className="default-watermark-setting">
                    <label className="checkbox-label"><input type="checkbox" checked={output.watermark?.enabled ?? false} onChange={event => setOutput({ ...output, watermark: { enabled: event.target.checked, text: output.watermark?.text ?? "", style: output.watermark?.style ?? "moving" } })} /><ShieldCheck size={16} /> Watermark semua clip</label>
                    {output.watermark?.enabled && <><label htmlFor="default-watermark-name">Nama akun</label><input id="default-watermark-name" className="social-input" placeholder="@namaakun" maxLength={60} required value={output.watermark.text} onChange={event => setOutput({ ...output, watermark: { ...output.watermark!, text: event.target.value } })} /><small>Posisi berpindah dengan penanda tengah tipis. Untuk posting TikTok, versi bersih disiapkan terpisah.</small></>}
                  </div>
                </fieldset>
              </details>
            </form>

            {jobError && <div className="inline-error" role="alert">
              <CircleAlert size={17} />
              <span>
                {jobError}
              </span>
            </div>}
            {isProcessing && <section className="progress-card" aria-live="polite">
              <span className="progress-icon">
                <LoaderCircle size={21} className="spin" />
              </span>
              <div>
                <div className="progress-heading">
                  <strong>
                    {job?.stage || "Mengirim video ke engine…"}
                  </strong>
                  <span>{job?.progress ?? 0}%</span>
                </div>
                <div className="progress-track" role="progressbar" aria-label="Proses video" aria-valuenow={job?.progress ?? 0} aria-valuemin={0} aria-valuemax={100}>
                  <span style={{ width: `${job?.progress ?? 0}%` }} />
                </div>
                <p>
                  {job?.metadata?.sourceTitle || "Mengambil video → membaca ucapan → memilih momen → membuat MP4"}
                </p>
                {monitorError && <p className="monitor-warning">
                  {monitorError}
                </p>}
              </div>
            </section>}

            {!clips.length ? <section className="empty-workspace">
              <div className="empty-illustration" aria-hidden="true">
                <div className="empty-film">
                  <Video size={25} />
                  <span />
                  <span />
                  <span />
                </div>
                <span className="empty-cut">
                  <Scissors size={17} />
                </span>
              </div>
              <h2>
                {isProcessing ? "Clip kamu sedang disiapkan" : "Belum ada clip"}
              </h2>
              <p>
                {isProcessing ? "Hasil akan muncul di sini setelah video selesai diproses." : "Hasil clip muncul di sini, lengkap dengan preview, timestamp, dan transkrip dari video sumber."}
              </p>
              {!isProcessing && <button type="button" className="text-button" onClick={showSample}>Lihat seperti apa hasilnya <ArrowRight size={14} /></button>}
              <div className="empty-features">
                <span><Film size={15} /> Momen dari isi video</span>
                <span><Captions size={15} /> Subtitle ucapan asli</span>
                <span><ArrowDownToLine size={15} /> File MP4 siap diunduh</span>
              </div>
            </section> : <>
              {sampleMode && <div className="sample-banner">
                <span className="sample-tag">Contoh</span>
                <p>Ini ilustrasi hasil, belum berasal dari link kamu. Preview video dan unduhan tersedia setelah proses selesai.</p>
                <button type="button" onClick={newProject} className="text-button">Gunakan video saya <ArrowRight size={14} /></button>
              </div>}
              <section className="results-section" aria-label="Hasil clip">
                <div className="results-heading">
                  <div>
                    <h2>
                      {sampleMode ? "Contoh hasil clip" : `${clips.length} clip dari video kamu`}
                    </h2>
                    <p>
                      {sourceTitle}
                      {sourceDuration ? <>
                        <span className="meta-divider">·</span>
                        {formatTime(sourceDuration)}
                      </> : null}
                      {job?.metadata?.sourceAuthor ? <>
                        <span className="meta-divider">·</span>
                        {job.metadata.sourceAuthor}
                      </> : null}
                    </p>
                    {!sampleMode && job?.metadata?.focus && <p className="result-focus">Kata kunci: <strong>{job.metadata.focus}</strong></p>}
                  </div>
                  <div className="result-actions">
                    {!sampleMode && resultSourceUrl && <a className="text-button" href={resultSourceUrl} target="_blank" rel="noreferrer">Video sumber <ExternalLink size={13} /></a>}
                    <button type="button" className="text-button" disabled={workflowBusy} onClick={newProject}><Plus size={14} /> Video baru</button>
                  </div>
                </div>
                {!sampleMode && job?.clipEdit && ["queued", "processing", "failed", "interrupted"].includes(job.clipEdit.status) && <div className={editPending ? "clip-edit-status" : "clip-edit-status has-error"} role={editPending ? "status" : "alert"}>
                  {editPending ? <LoaderCircle size={16} className="spin" /> : <CircleAlert size={16} />}
                  <div><strong>Clip {String(job.clipEdit.clipId).padStart(2, "0")} · {job.clipEdit.stage}</strong><p>{editPending ? "Preview dan unduhan saat ini masih memakai hasil sebelumnya." : job.clipEdit.error}</p>{monitorError && <p>{monitorError}</p>}</div>
                  <button type="button" className="text-button" disabled={!job.metadata?.editAvailable} onClick={() => { setSelectedId(job.clipEdit!.clipId); setEditOpen(true); }}>Buka editor</button>
                </div>}
                <div className="review-workspace">
                  <section className="clip-list-panel">
                    <div className="clip-list-heading">
                      <strong>Pilih clip <span>
                          {clips.length}
                        </span></strong>
                      <select aria-label="Urutkan clip" value={sort} onChange={(event) => setSort(event.target.value)}>
                        <option value="time">Urutan video</option>
                        <option value="score">Skor tertinggi</option>
                      </select>
                    </div>
                    <div className="clip-list">
                      {orderedClips.map((clip) => <button type="button" key={clip.id} className={selectedClip?.id === clip.id ? "clip-row is-selected" : "clip-row"} onClick={() => { setSelectedId(clip.id); setMediaError(false); setDownloadError(""); setEditOpen(false); }} aria-pressed={selectedClip?.id === clip.id}>
                        <span className="clip-number">
                          {String(clip.id).padStart(2, "0")}
                        </span>
                        <span className="clip-row-copy">
                          <strong>
                            {clip.title}
                          </strong>
                          <small>{formatTime(clip.start)} – {formatTime(clip.end)}<span> {Math.round(clip.duration)} dtk</span></small>
                          <span className="clip-reason">
                            {clip.reason}
                          </span>
                        </span>
                        <ChevronRight size={15} />
                      </button>)}
                    </div>
                    <div className="clip-list-footer">
                      <ShieldCheck size={14} />
                      <span>Periksa konteks dan subtitle sebelum dibagikan.</span>
                    </div>
                  </section>
                  <section className="preview-panel" aria-label="Preview clip">
                    <div className="preview-heading">
                      <div>
                        <span className="clip-label">CLIP {String(selectedClip?.id ?? 1).padStart(2, "0")}</span>
                        <h3>
                          {selectedClip?.title}
                        </h3>
                      </div>
                      <span className="duration-badge"><Clock3 size={13} />{Math.round(selectedClip?.duration ?? 0)} detik</span>
                    </div>
                    <div className="preview-body">
                      <div className="video-stage">
                        {selectedClip?.mediaUrl ? <video key={selectedClip.mediaUrl} src={`${ENGINE_URL}${selectedClip.mediaUrl}`} controls playsInline preload="metadata" onError={() => setMediaError(true)} aria-label={`Preview ${selectedClip.title}`} /> : <div className="sample-preview">
                          <Film size={29} />
                          <strong>Preview video</strong>
                          <p>Video asli akan tampil di sini.</p>
                          <span>Contoh tampilan · {renderOutput.ratio}</span>
                        </div>}
                        {mediaError && <div className="media-error" role="alert">Preview belum bisa dimuat. Pastikan engine aktif, lalu buka ulang hasil dari riwayat.</div>}
                      </div>
                      <div className="clip-details">
                        <div className="detail-fact">
                          <span>Posisi di video sumber</span>
                          <strong>{formatTime(selectedClip?.start ?? 0)} – {formatTime(selectedClip?.end ?? 0)}</strong>
                        </div>
                        <div className="detail-fact">
                          <span>Format hasil</span>
                          <strong>{renderOutput.ratio} · {renderOutput.resolution}</strong>
                        </div>
                        <div className="detail-fact">
                          <span>Pemilihan momen</span>
                          <strong>
                            {sampleMode ? "Ilustrasi" : selectedClip?.edited ? "Waktu disunting manual" : job?.metadata?.providerStatus === "used" ? "Analisis AI + transkrip" : "Analisis transkrip lokal"}
                          </strong>
                        </div>
                        {selectedClip?.edited ? <div className="score-note"><span>Waktu potong <strong className="manual-edit-label">Disunting</strong></span><p>Periksa kembali awal dan akhir ucapan pada preview.</p></div> : <div className="score-note">
                          <span>Skor pemilihan <strong>
                              {selectedClip?.score}
                              <small>/100</small>
                            </strong></span>
                          <p>Untuk membandingkan momen, bukan prediksi jumlah penonton.</p>
                        </div>}
                        {!sampleMode && job?.status === "completed" && <button type="button" className="secondary-button edit-clip-button" aria-expanded={editOpen} aria-controls="clip-editor-panel" disabled={editSubmitting || !job.metadata?.editAvailable} onClick={() => setEditOpen(!editOpen)}><Scissors size={14} /> Atur waktu clip</button>}
                        {!sampleMode && job?.status === "completed" && <button type="button" className="secondary-button edit-clip-button" aria-expanded={publisherOpen} aria-controls="clip-publisher-panel" disabled={editSubmitting || editPending || !job.metadata?.editAvailable} onClick={() => setPublisherOpen(!publisherOpen)}><CalendarClock size={14} /> Watermark & posting</button>}
                        {!sampleMode && job?.metadata?.editUnavailableReason && <small className="editor-unavailable">{job.metadata.editUnavailableReason}</small>}
                        <button type="button" className="primary-button download-button" disabled={sampleMode || !selectedClip?.mediaUrl || downloadBusy} onClick={() => { if (selectedClip?.mediaUrl) void downloadFile(selectedClip.mediaUrl, `clip-${String(selectedClip.id).padStart(2, "0")}.mp4`); }}>{downloadBusy ? <LoaderCircle size={16} className="spin" /> : <ArrowDownToLine size={16} />}Unduh clip MP4</button>
                        {selectedClip?.subtitleUrl && !sampleMode && <button type="button" className="text-button subtitle-download" disabled={downloadBusy} onClick={() => downloadFile(selectedClip.subtitleUrl!, `clip-${selectedClip.id}.srt`)}><Captions size={14} /> Unduh subtitle SRT</button>}
                        {sampleMode && <small className="sample-download-note">Unduhan aktif untuk hasil video kamu.</small>}
                        {downloadError && <p className="download-error" role="alert">
                          {downloadError}
                        </p>}
                      </div>
                    </div>
                    {editOpen && selectedClip && job?.metadata?.editAvailable && sourceDuration && <ClipEditor key={`${job.id}:${selectedClip.id}:${selectedClip.mediaUrl}`} jobId={job.id} sourceDuration={sourceDuration} clip={selectedClip} edit={job.clipEdit?.clipId === selectedClip.id ? job.clipEdit : undefined} busy={editSubmitting || editPending} onSave={saveClipTimes} onClose={() => setEditOpen(false)} />}
                    {publisherOpen && selectedClip && job?.status === "completed" && job.metadata?.editAvailable && <ClipPublisher key={`${job.id}:${selectedClip.id}:${selectedClip.mediaUrl}`} jobId={job.id} clip={selectedClip} watermark={renderOutput.watermark} onManageAccounts={() => setView("publish")} onClose={() => setPublisherOpen(false)} />}
                    <div className="detail-tabs" role="tablist" aria-label="Detail clip">
                      <button type="button" role="tab" id="transcript-tab" aria-controls="clip-detail" aria-selected={detailTab === "transcript"} className={detailTab === "transcript" ? "is-active" : ""} onClick={() => setDetailTab("transcript")}><Captions size={14} /> Transkrip clip</button>
                      <button type="button" role="tab" id="notes-tab" aria-controls="clip-detail" aria-selected={detailTab === "notes"} className={detailTab === "notes" ? "is-active" : ""} onClick={() => setDetailTab("notes")}><Film size={14} /> Alasan dipilih</button>
                    </div>
                    <div id="clip-detail" role="tabpanel" aria-labelledby={detailTab === "transcript" ? "transcript-tab" : "notes-tab"} className="transcript-content">
                      {detailTab === "transcript" ? <>
                        <span className="transcript-time">
                          {formatTime(selectedClip?.start ?? 0)}
                        </span>
                        <p>
                          {selectedClip?.transcript || selectedClip?.hook || "Transkrip tidak tersedia untuk hasil ini."}
                        </p>
                      </> : <>
                        <span className="transcript-time">
                          <Film size={15} />
                        </span>
                        <div>
                          <p>
                            {selectedClip?.reason}
                          </p>
                          {!sampleMode && !selectedClip?.edited && job?.metadata?.fallbackReason && <p className="fallback-note">AI tidak digunakan: {job.metadata.fallbackReason} Pemilihan tetap memakai transkrip video.</p>}
                        </div>
                      </>}
                    </div>
                  </section>
                </div>
                {sourceDuration && <div className="source-timeline">
                  <div className="timeline-label">
                    <span>Posisi clip di video sumber</span>
                    <span>
                      {formatTime(sourceDuration)}
                    </span>
                  </div>
                  <div className="timeline-track">
                    {clips.map((clip) => <button type="button" key={clip.id} aria-label={`Pilih clip ${clip.id} pada ${formatTime(clip.start)}`} className={clip.id === selectedClip?.id ? "timeline-marker is-selected" : "timeline-marker"} style={{ left: `${Math.min(100, clip.start / sourceDuration * 100)}%`, width: `${Math.min(100 - clip.start / sourceDuration * 100, Math.max(1, (clip.end - clip.start) / sourceDuration * 100))}%` }} onClick={() => { setSelectedId(clip.id); setMediaError(false); setEditOpen(false); }} />)}
                  </div>
                  <div className="timeline-ticks">
                    {[0, 0.25, 0.5, 0.75, 1].map((position) => <span key={position}>
                      {formatTime(sourceDuration * position)}
                    </span>)}
                  </div>
                </div>}
              </section>
            </>}
            <footer className="workspace-footer">
              <span><Monitor size={13} /> Diproses di engine lokal</span>
              <button type="button" className="text-button" onClick={openProviderSettings}>AI: {providerLabel(provider.provider)} <Settings2 size={13} /></button>
            </footer>
          </>
          )}
        </main>
      </div>

      {providerOpen && <dialog ref={providerDialog} className="provider-dialog" aria-labelledby="provider-title" onCancel={() => setProviderOpen(false)} onClick={(event) => { if (event.target === event.currentTarget) setProviderOpen(false); }}>
        <div className="dialog-inner">
          <header>
            <div>
              <span className="page-kicker">PENGATURAN</span>
              <h2 id="provider-title">AI untuk memilih momen</h2>
              <p>Hubungkan model untuk membantu menilai isi transkrip.</p>
            </div>
            <button type="button" className="icon-button" aria-label="Tutup pengaturan AI" onClick={() => setProviderOpen(false)}>
              <X size={18} />
            </button>
          </header>
          <div className="provider-choice-grid">
            {(["nine_router", "ollama", "openai_compatible"] as ProviderKind[]).map((kind) => <button type="button" aria-pressed={providerDraft.provider === kind} className={providerDraft.provider === kind ? "is-active" : ""} key={kind} onClick={() => chooseProvider(kind)}>
              <strong>
                {providerLabel(kind)}
              </strong>
              <small>
                {kind === "nine_router" ? "Router model" : kind === "ollama" ? "Model lokal" : "Endpoint kustom"}
              </small>
            </button>)}
          </div>
          <div className="provider-form">
            <label htmlFor="provider-base">Base URL</label>
            <input id="provider-base" value={providerDraft.baseUrl} onChange={(event) => setProviderDraft({ ...providerDraft, baseUrl: event.target.value })} spellCheck={false} />
            <label htmlFor="provider-key">API key</label>
            <div className="secret-input">
              <input id="provider-key" type="password" autoComplete="off" value={providerDraft.apiKey} onChange={(event) => setProviderDraft({ ...providerDraft, apiKey: event.target.value })} placeholder={providerDraft.hasApiKey ? "Kosongkan untuk memakai key tersimpan" : "API key provider"} />
              <LockKeyhole size={15} />
            </div>
            <label htmlFor="provider-model">Model</label>
            <input id="provider-model" value={providerDraft.model} onChange={(event) => setProviderDraft({ ...providerDraft, model: event.target.value })} spellCheck={false} />
            <label htmlFor="provider-timeout">Batas waktu (detik)</label>
            <input id="provider-timeout" type="number" min="10" max="300" value={providerDraft.timeoutSeconds} onChange={(event) => setProviderDraft({ ...providerDraft, timeoutSeconds: Number(event.target.value) })} />
          </div>
          <div className="provider-help">
            <ShieldCheck size={16} />
            <p>Key disimpan oleh engine lokal. Tanpa AI yang terhubung, momen dipilih dari analisis transkrip.</p>
          </div>
          {providerNotice && <div className={`provider-notice ${providerNotice.type}`} role="status">
            {providerNotice.type === "ok" ? <Check size={16} /> : <CircleAlert size={16} />}
            {providerNotice.text}
          </div>}
          <footer>
            <button type="button" className="secondary-button" onClick={testProviderConnection} disabled={providerBusy !== null}>{providerBusy === "test" ? <LoaderCircle size={15} className="spin" /> : <RefreshCw size={15} />} Tes koneksi</button>
            <button type="button" className="primary-button" onClick={saveProviderSettings} disabled={providerBusy !== null}>{providerBusy === "save" && <LoaderCircle size={15} className="spin" />}Simpan pengaturan</button>
          </footer>
        </div>
      </dialog>}
      {toast && <div className="toast" role="status">
        <Check size={16} />
        {toast}
      </div>}
    </div>
  );
}
