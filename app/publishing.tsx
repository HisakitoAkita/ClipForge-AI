"use client";

import { ArrowDownToLine, CalendarClock, Check, CircleAlert, ExternalLink, LoaderCircle, Music2, RefreshCw, Send, ShieldCheck, X, Youtube } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ENGINE_URL, jsonRequest } from "./engine-client";

type Platform = "youtube" | "tiktok";
type Destination = Platform | "download";
export type Watermark = { enabled: boolean; text: string; style: "moving" | "corner" };
type Account = { id: string; platform: Platform; name: string; handle: string };
type AppConfig = { clientId: string; hasSecret: boolean; configured: boolean; publicPostingApproved: boolean; redirectUri: string };
type Connections = { apps: Record<Platform, AppConfig>; accounts: Account[]; storage: string };
type Creator = { nickname: string; privacyOptions: string[]; maxDuration: number; commentDisabled?: boolean; duetDisabled?: boolean; stitchDisabled?: boolean };
type Publication = {
  id: string; jobId: string; clipId: number; clipTitle: string; platform: Destination;
  status: "preparing" | "ready" | "scheduled" | "publishing" | "processing" | "completed" | "failed" | "needs_review" | "cancelled";
  createdAt: string; scheduledAt?: string; mediaUrl?: string; duration?: number; watermark: Watermark;
  accountName?: string; accountHandle?: string; description?: string; privacy?: string; error?: string | null; outcome?: string; platformUrl?: string | null;
};
type Queue = { publications: Publication[]; schedulerRunning: boolean; lateGraceMinutes: number };
const names = { youtube: "YouTube Shorts", tiktok: "TikTok", download: "Unduh dengan watermark" };
const privacyNames: Record<string, string> = { private: "Privat", unlisted: "Tidak publik (unlisted)", public: "Publik", SELF_ONLY: "Hanya saya", PUBLIC_TO_EVERYONE: "Semua orang", MUTUAL_FOLLOW_FRIENDS: "Teman", FOLLOWER_OF_CREATOR: "Pengikut" };
const statusNames = { preparing: "Menyiapkan video", ready: "Preview siap", scheduled: "Terjadwal", publishing: "Mengunggah", processing: "Diproses platform", completed: "Selesai", failed: "Gagal", needs_review: "Perlu diperiksa", cancelled: "Dibatalkan" };
const uploading = (record: Publication | null) => Boolean(record && ["preparing", "scheduled", "publishing", "processing"].includes(record.status));
const errorText = (error: unknown) => error instanceof Error ? error.message : "Permintaan belum berhasil. Periksa koneksi engine.";
const post = <T,>(path: string, body: object) => jsonRequest<T>(path, { method: "POST", body: JSON.stringify(body), signal: AbortSignal.timeout(120000) });
const formatDate = (value: string) => new Date(value).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" });
const validSchedule = (value: string) => Boolean(value && Number.isFinite(new Date(value).getTime()));

function useConnections() {
  const [data, setData] = useState<Connections | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true, loading = false;
    async function refresh() {
      if (loading) return;
      loading = true;
      try {
        const next = await jsonRequest<Connections>("/api/social");
        if (active) { setData(next); setError(""); }
      } catch (error) { if (active) setError(errorText(error)); }
      finally { loading = false; }
    }
    void refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);
  return { data, setData, error };
}

function PlatformIcon({ platform }: { platform: Destination }) {
  return platform === "youtube" ? <Youtube size={21} /> : platform === "tiktok" ? <Music2 size={21} /> : <ShieldCheck size={21} />;
}

function AppSettings({ platform, config, onSaved }: { platform: Platform; config: AppConfig; onSaved: (data: Connections) => void }) {
  const [clientId, setClientId] = useState(config.clientId);
  const [secret, setSecret] = useState("");
  const [approved, setApproved] = useState(config.publicPostingApproved);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const saving = useRef(false);
  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (saving.current) return;
    saving.current = true; setBusy(true); setNotice("");
    try {
      onSaved(await post<Connections>(`/api/social/apps/${platform}`, { clientId, clientSecret: secret, publicPostingApproved: approved }));
      setSecret(""); setNotice("Konfigurasi tersimpan. Sekarang hubungkan akun.");
    } catch (error) { setNotice(errorText(error)); }
    finally { saving.current = false; setBusy(false); }
  }
  return <details className="social-app-settings">
    <summary>{config.configured ? "Pengaturan koneksi" : "Siapkan koneksi aplikasi"}</summary>
    <form onSubmit={save}>
      <p>{platform === "youtube" ? "Aktifkan YouTube Data API v3 dan buat OAuth client bertipe Desktop app di Google Cloud." : "Daftarkan aplikasi Desktop dengan Login Kit dan Content Posting API (video.publish) di TikTok for Developers."}</p>
      <a className="text-button" href={platform === "youtube" ? "https://console.cloud.google.com/apis/credentials" : "https://developers.tiktok.com/"} target="_blank" rel="noreferrer">Buka pengaturan {platform === "youtube" ? "Google Cloud" : "TikTok"} <ExternalLink size={13} /></a>
      <label htmlFor={`${platform}-client`}>{platform === "youtube" ? "Client ID" : "Client key"}</label>
      <input id={`${platform}-client`} className="social-input" required maxLength={300} value={clientId} onChange={event => setClientId(event.target.value)} autoComplete="off" disabled={busy} />
      <label htmlFor={`${platform}-secret`}>Client secret {platform === "youtube" && "(jika disediakan)"}</label>
      <input id={`${platform}-secret`} className="social-input" type="password" value={secret} maxLength={500} onChange={event => setSecret(event.target.value)} autoComplete="new-password" placeholder={config.hasSecret ? "Sudah tersimpan · kosongkan untuk mempertahankan" : "Masukkan dari pengaturan aplikasi"} required={platform === "tiktok" && !config.hasSecret} disabled={busy} />
      <label htmlFor={`${platform}-redirect`}>Alamat callback {platform === "tiktok" && "untuk didaftarkan di Login Kit Desktop"}</label>
      <input id={`${platform}-redirect`} className="social-input callback-input" readOnly value={config.redirectUri} onFocus={event => event.target.select()} />
      <label className="social-checkbox"><input type="checkbox" checked={approved} onChange={event => setApproved(event.target.checked)} disabled={busy} />Aplikasi ini sudah lolos audit untuk posting publik</label>
      <p className="social-help">Centang hanya setelah persetujuan platform. Tanpa audit, unggahan dibatasi privat.</p>
      <button className="secondary-button" disabled={busy}>{busy ? <LoaderCircle size={15} className="spin" /> : <Check size={15} />} Simpan koneksi</button>
      {notice && <p className="social-notice" role="status">{notice}</p>}
    </form>
  </details>;
}

export function PublishingWorkspace({ onOpenClip }: { onOpenClip: (jobId: string, clipId: number) => void }) {
  const { data, setData, error } = useConnections();
  const [queue, setQueue] = useState<Queue | null>(null);
  const [queueError, setQueueError] = useState("");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [login, setLogin] = useState<{ url: string; platform: Platform } | null>(null);
  useEffect(() => {
    let active = true, loading = false;
    async function refresh() {
      if (loading) return;
      loading = true;
      try {
        const next = await jsonRequest<Queue>("/api/publications");
        if (active) { setQueue(next); setQueueError(""); }
      } catch (error) { if (active) setQueueError(errorText(error)); }
      finally { loading = false; }
    }
    void refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);
  async function action(key: string, task: () => Promise<void>) {
    if (busy) return;
    setBusy(key); setNotice("");
    try { await task(); }
    catch (error) { setNotice(errorText(error)); }
    finally { setBusy(""); }
  }
  async function queueAction(record: Publication, verb: "check" | "cancel") {
    await action(record.id, async () => {
      const updated = await post<Publication>(`/api/publications/${record.id}/${verb}`, {});
      setQueue(previous => previous && ({ ...previous, publications: previous.publications.map(item => item.id === record.id ? updated : item) }));
      setNotice(verb === "cancel" ? "Jadwal dibatalkan. Video belum dikirim." : "Status diperiksa tanpa mengulang unggahan.");
    });
  }
  async function disconnectAccount(accountId: string) {
    await action(accountId, async () => {
      setData(await post<Connections>(`/api/social/accounts/${accountId}/disconnect`, {}));
      setNotice("Koneksi akun dan izin aplikasi dicabut.");
    });
  }
  async function connectAccount(platform: Platform) {
    await action(platform, async () => {
      const result = await post<{ url: string }>(`/api/social/authorize/${platform}`, {});
      setLogin({ ...result, platform });
      window.open(result.url, "_blank", "noopener,noreferrer");
      setNotice("Selesaikan login dan pemberian izin di halaman platform. Akun akan muncul di sini setelah terhubung.");
    });
  }
  return <div className="publishing-workspace">
    <div className="social-guidance"><CalendarClock size={19} /><p>Jadwal tersimpan di perangkat. Biarkan engine aktif dan komputer menyala pada waktu pengiriman. Jadwal yang terlewat lebih dari 15 menit perlu ditinjau kembali.</p></div>
    <section aria-labelledby="accounts-title">
      <div className="social-section-title"><div><h2 id="accounts-title">Akun tujuan</h2><p>Login melalui halaman resmi platform, lalu berikan izin unggah.</p></div><span className="subtle-badge">{data ? `${data.accounts.length} akun terhubung` : "Memuat akun"}</span></div>
      {error && <p className="social-error" role="alert">{error}</p>}
      <div className="social-accounts-grid">
        {data && (["youtube", "tiktok"] as Platform[]).map(platform => <article key={platform} className="social-account-card">
          <header><span className={`social-platform-icon ${platform}`}><PlatformIcon platform={platform} /></span><div><h3>{names[platform]}</h3><span>{data.apps[platform].publicPostingApproved ? "Akses publik dikonfigurasi" : "Mode privat · audit belum dikonfirmasi"}</span></div></header>
          {data.accounts.filter(account => account.platform === platform).map(account => <div className="connected-account" key={account.id}>
            <div><strong>{account.name}</strong><span>{account.handle || "Channel terhubung"}</span></div>
            <button type="button" className="text-button" disabled={!!busy} onClick={() => { void disconnectAccount(account.id); }}>Putuskan</button>
          </div>)}
          {!data.accounts.some(account => account.platform === platform) && <p className="unconnected-note">Belum ada akun terhubung.</p>}
          <button type="button" className="secondary-button connect-account-button" disabled={!!busy || !data.apps[platform].configured} onClick={() => { void connectAccount(platform); }}>{busy === platform ? <LoaderCircle size={15} className="spin" /> : <PlatformIcon platform={platform} />} Hubungkan akun{data.accounts.some(account => account.platform === platform) ? " lain" : ""}</button>
          {platform === "tiktok" && <p className="social-help">Posting API memakai versi bersih tanpa watermark tambahan. Persetujuan publik TikTok juga bergantung pada kelayakan aplikasinya.</p>}
          <AppSettings key={`${platform}:${data.apps[platform].clientId}`} platform={platform} config={data.apps[platform]} onSaved={setData} />
        </article>)}
      </div>
      {login && <a className="social-login-link" href={login.url} target="_blank" rel="noreferrer">Buka halaman login {names[login.platform]} <ExternalLink size={14} /></a>}
      {notice && <p className="social-notice" role="status">{notice}</p>}
    </section>
    <section className="publication-history" aria-labelledby="publication-title">
      <div className="social-section-title"><div><h2 id="publication-title">Posting & ekspor</h2><p>Status pengiriman dari akun tujuan. Upload belum tentu sudah tampil di profil.</p></div><span className="subtle-badge">{queue?.schedulerRunning ? "Penjadwal aktif" : "Penjadwal belum aktif"}</span></div>
      {queueError && <p className="social-error" role="alert">{queueError}</p>}
      {queue?.publications.length === 0 && <div className="publication-empty"><CalendarClock size={24} /><strong>Belum ada posting atau ekspor</strong><p>Buka hasil clip, lalu pilih Watermark & posting untuk menyiapkan video.</p></div>}
      {queue?.publications.map(record => <article className="publication-row" key={record.id}>
        <div className="publication-row-heading"><PlatformIcon platform={record.platform} /><div><strong>{record.clipTitle}</strong><p>{names[record.platform]}{record.accountName && ` · ${record.accountName}`}</p></div><span className={`publication-status status-${record.status}`}>{statusNames[record.status]}</span></div>
        <div className="publication-meta"><span>{record.scheduledAt ? `${formatDate(record.scheduledAt)} · waktu perangkat` : formatDate(record.createdAt)}</span>{record.privacy && <span>{privacyNames[record.privacy]}</span>}{record.watermark.enabled && <span>Watermark: {record.watermark.text}</span>}</div>
        {record.outcome && <p className="publication-outcome">{record.outcome}</p>}
        {record.error && <p className="social-error">{record.error}</p>}
        <div className="publication-actions">
          <button type="button" className="text-button" onClick={() => onOpenClip(record.jobId, record.clipId)}>Buka clip</button>
          {record.mediaUrl && <a className="text-button" href={`${ENGINE_URL}${record.mediaUrl}?download=1`}><ArrowDownToLine size={14} /> Unduh versi ini</a>}
          {record.platformUrl && <a className="text-button" href={record.platformUrl} target="_blank" rel="noreferrer">Buka di platform <ExternalLink size={13} /></a>}
          {record.status === "scheduled" && <button type="button" className="text-button" disabled={!!busy} onClick={() => queueAction(record, "cancel")}>Batalkan jadwal</button>}
          {["processing", "needs_review"].includes(record.status) && <button type="button" className="text-button" disabled={!!busy} onClick={() => queueAction(record, "check")}><RefreshCw size={13} /> Periksa status</button>}
        </div>
        {record.mediaUrl && <details className="publication-caption"><summary>{record.description ? "Lihat caption & versi video" : "Lihat versi video"}</summary>{record.description && <p>{record.description}</p>}<video src={`${ENGINE_URL}${record.mediaUrl}`} controls playsInline preload="none" aria-label={`Versi posting ${record.clipTitle}`} /></details>}
      </article>)}
    </section>
  </div>;
}

export default function ClipPublisher({ jobId, clip, watermark, onManageAccounts, onClose }: {
  jobId: string; clip: { id: number; title: string }; watermark?: Watermark; onManageAccounts: () => void; onClose: () => void;
}) {
  const { data, error: connectionError } = useConnections();
  const [destination, setDestination] = useState<Destination>("download");
  const [accountId, setAccountId] = useState("");
  const [creator, setCreator] = useState<Creator | null>(null);
  const [mark, setMark] = useState<Watermark>(watermark?.enabled ? watermark : { enabled: true, text: "", style: "moving" });
  const [record, setRecord] = useState<Publication | null>(null);
  const [title, setTitle] = useState(clip.title.slice(0, 100));
  const [description, setDescription] = useState("");
  const [hashtags, setHashtags] = useState("");
  const [privacy, setPrivacy] = useState("");
  const [kids, setKids] = useState("");
  const [synthetic, setSynthetic] = useState(false);
  const [interactions, setInteractions] = useState({ allowComment: false, allowDuet: false, allowStitch: false });
  const [commercial, setCommercial] = useState(false);
  const [ownBrand, setOwnBrand] = useState(false);
  const [brandedContent, setBrandedContent] = useState(false);
  const [musicConsent, setMusicConsent] = useState(false);
  const [brandConsent, setBrandConsent] = useState(false);
  const [consent, setConsent] = useState(false);
  const [timing, setTiming] = useState("now");
  const [schedule, setSchedule] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [timezone, setTimezone] = useState("");
  const working = useRef(false);
  const account = data?.accounts.find(item => item.id === accountId);
  const preparing = record?.status === "preparing";
  const locked = busy || Boolean(record && !["ready", "failed"].includes(record.status));
  const rendered = record?.status === "ready";
  const combinedCaption = [description.trim(), hashtags.trim()].filter(Boolean).join("\n\n");
  useEffect(() => { queueMicrotask(() => setTimezone(Intl.DateTimeFormat().resolvedOptions().timeZone)); }, []);
  useEffect(() => {
    if (!accountId) return;
    let active = true;
    void jsonRequest<Creator>(`/api/social/accounts/${accountId}/creator`, { signal: AbortSignal.timeout(120000) }).then(info => {
      if (active) { setCreator(info); setError(""); }
    }).catch(error => { if (active) setError(errorText(error)); });
    return () => { active = false; };
  }, [accountId]);
  const recordId = record?.id;
  const recordActive = uploading(record);
  useEffect(() => {
    if (!recordId || !recordActive) return;
    let active = true, loading = false;
    const timer = window.setInterval(async () => {
      if (loading) return;
      loading = true;
      try { const next = await jsonRequest<Publication>(`/api/publications/${recordId}`); if (active) { setRecord(next); setError(""); } }
      catch (error) { if (active) setError(errorText(error)); }
      finally { loading = false; }
    }, 2500);
    return () => { active = false; window.clearInterval(timer); };
  }, [recordId, recordActive]);

  function resetPreview() { setRecord(null); setConsent(false); setNotice(""); setError(""); }
  function chooseDestination(value: Destination) {
    setDestination(value); setAccountId(""); setCreator(null); setPrivacy(""); setMusicConsent(false); setBrandConsent(false); setInteractions({ allowComment: false, allowDuet: false, allowStitch: false }); resetPreview();
  }
  function chooseAccount(value: string) {
    setAccountId(value); setCreator(null); setPrivacy(""); setConsent(false); setMusicConsent(false); setBrandConsent(false); setInteractions({ allowComment: false, allowDuet: false, allowStitch: false });
    resetPreview();
    const selected = data?.accounts.find(item => item.id === value);
    if (selected) { setMark(previous => ({ ...previous, text: selected.handle || selected.name })); }
  }
  async function prepare() {
    if (working.current) return;
    working.current = true; setBusy(true); setError(""); setNotice("");
    try {
      const next = await post<Publication>("/api/publications/prepare", { jobId, clipId: clip.id, platform: destination, watermark: destination === "tiktok" ? { ...mark, enabled: false } : mark });
      setRecord(next); setConsent(false);
    } catch (error) { setError(errorText(error)); }
    finally { working.current = false; setBusy(false); }
  }
  async function send() {
    if (!record || working.current) return;
    working.current = true; setBusy(true); setError(""); setNotice("");
    try {
      if (timing === "schedule" && (!schedule || !Number.isFinite(new Date(schedule).getTime()))) throw new Error("Isi tanggal dan jam pengiriman.");
      const next = await post<Publication>(`/api/publications/${record.id}/queue`, {
        accountId, title, description, hashtags, privacy, madeForKids: kids === "yes", synthetic, ...interactions,
        ownBrand: commercial && ownBrand, brandedContent: commercial && brandedContent, musicConsent, brandConsent, consent,
        scheduledAt: timing === "schedule" ? new Date(schedule).toISOString() : null,
      });
      setRecord(next); setNotice(timing === "schedule" ? "Jadwal tersimpan. Pengiriman berjalan saat engine aktif." : "Masuk antrean pengiriman. Status akan diperbarui setelah konfirmasi platform.");
    } catch (error) {
      // A timed-out POST may already be committed. Read the same record; never submit a second upload automatically.
      try { setRecord(await jsonRequest<Publication>(`/api/publications/${record.id}`)); }
      catch { /* Keep the preview id so its status can be checked in Posting & akun. */ }
      setError(`${errorText(error)} Periksa juga status di Posting & akun sebelum mencoba lagi.`);
    } finally { working.current = false; setBusy(false); }
  }
  const canSend = rendered && !!account && !!creator && !!privacy && consent && (timing !== "schedule" || validSchedule(schedule)) && (destination !== "youtube" || !!kids && !!title.trim()) && (destination !== "tiktok" || musicConsent && (!commercial || ownBrand || brandedContent) && (!brandedContent || brandConsent));
  return <section className="clip-publisher" id="clip-publisher-panel" aria-labelledby="clip-publisher-title">
    <header className="publisher-heading"><div><h3 id="clip-publisher-title">Watermark & posting</h3><p>Siapkan versi clip untuk akun tujuan, lalu periksa sebelum dikirim.</p></div><button type="button" className="icon-button" onClick={onClose} aria-label="Tutup watermark dan posting"><X size={17} /></button></header>
    {connectionError && destination !== "download" && <p className="social-error" role="alert">{connectionError}</p>}
    <div className="publisher-grid">
      <div className="publisher-fields">
        <label htmlFor="publication-destination">Tujuan clip</label>
        <select id="publication-destination" className="social-input" value={destination} onChange={event => chooseDestination(event.target.value as Destination)} disabled={locked}>
          <option value="download">Unduh dengan watermark</option><option value="youtube">YouTube Shorts</option><option value="tiktok">TikTok</option>
        </select>
        {destination !== "download" && <>
          <label htmlFor="publication-account">Akun yang akan menerima clip</label>
          <select id="publication-account" className="social-input" value={accountId} onChange={event => chooseAccount(event.target.value)} disabled={locked}><option value="">Pilih akun terhubung</option>{data?.accounts.filter(item => item.platform === destination).map(item => <option key={item.id} value={item.id}>{item.name}{item.handle && ` · ${item.handle}`}</option>)}</select>
          <button type="button" className="text-button manage-accounts-link" onClick={onManageAccounts}>Hubungkan / kelola akun <ExternalLink size={13} /></button>
          {creator && <p className="creator-note">Tujuan: <strong>{creator.nickname}</strong> · batas {creator.maxDuration} detik</p>}
        </>}
        {destination === "tiktok" ? <p className="watermark-policy">Versi TikTok dirender dari sumber tanpa watermark tambahan, sesuai aturan Content Posting API. Untuk file dengan nama akun TikTok, pilih Unduh dengan watermark.</p> : <>
          <label className="social-checkbox"><input type="checkbox" checked={mark.enabled} onChange={event => { setMark({ ...mark, enabled: event.target.checked }); resetPreview(); }} disabled={locked} />Watermark tertanam di video</label>
          {mark.enabled && <><label htmlFor="watermark-account-name">Nama akun / teks watermark</label><input className="social-input" id="watermark-account-name" value={mark.text} maxLength={60} placeholder="@namaakun" onChange={event => { setMark({ ...mark, text: event.target.value }); resetPreview(); }} disabled={locked} /><label htmlFor="watermark-style">Penempatan</label><select className="social-input" id="watermark-style" value={mark.style} onChange={event => { setMark({ ...mark, style: event.target.value as Watermark["style"] }); resetPreview(); }} disabled={locked}><option value="moving">Berpindah posisi + penanda tengah tipis</option><option value="corner">Tetap di bagian atas</option></select><p className="social-help">Nama dibakar ke piksel video. Posisi berpindah menyulitkan crop; watermark tetap bisa dihapus dengan penyuntingan.</p></>}
        </>}
        <button type="button" className="secondary-button prepare-publication-button" disabled={locked || destination !== "tiktok" && mark.enabled && !mark.text.trim()} onClick={prepare}>{busy || preparing ? <LoaderCircle size={15} className="spin" /> : <ShieldCheck size={15} />}{preparing ? "Menyiapkan preview…" : record?.status === "ready" ? "Render preview baru" : "Siapkan preview"}</button>
        {destination !== "download" && <>
          {destination === "youtube" && <><label htmlFor="publication-title">Judul YouTube</label><input className="social-input" id="publication-title" value={title} maxLength={100} onChange={event => { setTitle(event.target.value); setConsent(false); }} disabled={locked} /></>}
          <label htmlFor="publication-description">{destination === "youtube" ? "Deskripsi" : "Caption"}</label><textarea className="social-input" id="publication-description" rows={4} value={description} maxLength={destination === "tiktok" ? 2200 : 5000} placeholder="Tulis konteks clip dengan kata-katamu sendiri." onChange={event => { setDescription(event.target.value); setConsent(false); }} disabled={locked} />
          <label htmlFor="publication-hashtags">Hashtag</label><input className="social-input" id="publication-hashtags" value={hashtags} maxLength={1000} placeholder="#podcast #cerita · pisahkan dengan spasi" onChange={event => { setHashtags(event.target.value); setConsent(false); }} disabled={locked} /><p className="social-help">Ditambahkan setelah caption. Hashtag tidak dibuat otomatis.</p>
          <label htmlFor="publication-privacy">Siapa yang bisa menonton?</label><select className="social-input" id="publication-privacy" value={privacy} disabled={locked || !creator} onChange={event => { setPrivacy(event.target.value); setConsent(false); }}><option value="">Pilih privasi</option>{creator?.privacyOptions.map(value => <option key={value} value={value} disabled={value === "SELF_ONLY" && commercial && brandedContent}>{privacyNames[value] || value}</option>)}</select>
          {creator?.privacyOptions.length === 1 && <p className="social-help">Aplikasi belum diaudit: hanya unggahan privat tersedia.</p>}
          {destination === "youtube" ? <><label htmlFor="publication-kids">Video ini dibuat untuk anak-anak?</label><select className="social-input" id="publication-kids" value={kids} disabled={locked} onChange={event => { setKids(event.target.value); setConsent(false); }}><option value="">Pilih kategori penonton</option><option value="no">Tidak dibuat untuk anak-anak</option><option value="yes">Ya, dibuat untuk anak-anak</option></select></> : <>
            <fieldset className="tiktok-interactions" disabled={locked || !creator}><legend>Izinkan interaksi</legend>{(["Comment", "Duet", "Stitch"] as const).map(flag => { const key = `allow${flag}` as keyof typeof interactions; const disabled = creator?.[`${flag.toLowerCase()}Disabled` as keyof Creator] === true; return <label key={flag} className={`social-checkbox ${disabled ? "unavailable" : ""}`}><input type="checkbox" checked={interactions[key]} disabled={disabled} onChange={event => { setInteractions({ ...interactions, [key]: event.target.checked }); setConsent(false); }} />{flag === "Comment" ? "Komentar" : flag}{disabled && " · dinonaktifkan akun"}</label>; })}</fieldset>
            <label className="social-checkbox"><input type="checkbox" checked={commercial} onChange={event => { setCommercial(event.target.checked); setConsent(false); }} disabled={locked} />Clip mempromosikan merek / produk</label>
            {commercial && <div className="commercial-settings"><label className="social-checkbox"><input type="checkbox" checked={ownBrand} onChange={event => { setOwnBrand(event.target.checked); setConsent(false); }} disabled={locked} />Merek sendiri</label><label className="social-checkbox"><input type="checkbox" checked={brandedContent} onChange={event => { setBrandedContent(event.target.checked); setConsent(false); }} disabled={locked || privacy === "SELF_ONLY"} />Kerja sama berbayar</label><p className="social-help">{brandedContent ? "Akan diberi label Paid partnership." : ownBrand ? "Akan diberi label Promotional content." : "Pilih setidaknya satu jenis promosi. Kerja sama berbayar memerlukan privasi selain Hanya saya."}</p></div>}
          </>}
          <label className="social-checkbox"><input type="checkbox" checked={synthetic} onChange={event => { setSynthetic(event.target.checked); setConsent(false); }} disabled={locked} />Konten sintetis / dihasilkan AI yang perlu diungkapkan</label>
        </>}
      </div>
      <div className="publisher-review">
        <div className="publication-preview">{record?.mediaUrl ? <video key={record.mediaUrl} src={`${ENGINE_URL}${record.mediaUrl}`} controls playsInline preload="metadata" aria-label="Preview versi ekspor dan posting" /> : <div><PlatformIcon platform={destination} /><strong>{preparing ? "Video sedang dirender" : "Preview versi yang akan dikirim"}</strong><p>{preparing ? "Watermark dan subtitle disiapkan dari video sumber." : "Klik Siapkan preview untuk memeriksa hasilnya."}</p></div>}</div>
        {record && <p className={`publication-status status-${record.status}`} role="status">{statusNames[record.status]}{record.duration && ` · ${Math.round(record.duration)} detik`}</p>}
        {record?.mediaUrl && <a className="text-button export-download-link" href={`${ENGINE_URL}${record.mediaUrl}?download=1`}><ArrowDownToLine size={15} /> Unduh versi ini</a>}
        {destination !== "download" && <>
          <div className="caption-preview"><span>Caption yang akan dikirim</span><p>{combinedCaption || "Caption belum diisi."}</p></div>
          <fieldset className="posting-timing" disabled={locked}><legend>Waktu pengiriman</legend><label className="social-checkbox"><input type="radio" name="posting-timing" checked={timing === "now"} onChange={() => { setTiming("now"); setConsent(false); }} />Kirim sekarang</label><label className="social-checkbox"><input type="radio" name="posting-timing" checked={timing === "schedule"} onChange={() => { setTiming("schedule"); setConsent(false); }} />Jadwalkan</label>{timing === "schedule" && <><label htmlFor="publication-schedule">Tanggal & jam ({timezone || "waktu perangkat"})</label><input className="social-input" type="datetime-local" id="publication-schedule" value={schedule} onChange={event => { setSchedule(event.target.value); setConsent(false); }} /><p className="social-help">Engine harus aktif pada jadwal ini. Platform mungkin membutuhkan waktu tambahan untuk memproses video.</p></>}</fieldset>
          {destination === "tiktok" && <><label className="social-checkbox consent-line"><input type="checkbox" checked={musicConsent} onChange={event => setMusicConsent(event.target.checked)} disabled={locked} /><span>Saya menyetujui <a href="https://www.tiktok.com/legal/page/global/music-usage-confirmation/en" target="_blank" rel="noreferrer">Music Usage Confirmation TikTok</a>.</span></label>{commercial && brandedContent && <label className="social-checkbox consent-line"><input type="checkbox" checked={brandConsent} onChange={event => setBrandConsent(event.target.checked)} disabled={locked} /><span>Saya menyetujui <a href="https://www.tiktok.com/legal/page/global/bc-policy/en" target="_blank" rel="noreferrer">Branded Content Policy</a>.</span></label>}</>}
          <label className="social-checkbox consent-line"><input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)} disabled={locked || !rendered || !account} /><span>Saya memiliki izin membagikan clip ini dan menyetujui pengiriman video serta caption di atas ke <strong>{account?.name || "akun yang dipilih"}</strong>{timing === "schedule" && validSchedule(schedule) ? ` pada ${formatDate(new Date(schedule).toISOString())}` : ""}.</span></label>
          <button type="button" className="primary-button publication-send-button" disabled={!canSend || busy} onClick={send}>{busy ? <LoaderCircle size={16} className="spin" /> : timing === "schedule" ? <CalendarClock size={16} /> : <Send size={16} />}{timing === "schedule" ? "Simpan jadwal posting" : "Kirim ke akun"}</button>
        </>}
        {record && ["scheduled", "publishing", "processing", "completed", "needs_review"].includes(record.status) && <button type="button" className="text-button manage-accounts-link" onClick={onManageAccounts}>Lihat status & jadwal <ExternalLink size={13} /></button>}
        {record?.outcome && <p className="social-notice">{record.outcome}</p>}
        {notice && <p className="social-notice" role="status">{notice}</p>}
        {(error || record?.error) && <p className="social-error" role="alert"><CircleAlert size={15} />{error || record?.error}</p>}
      </div>
    </div>
  </section>;
}
