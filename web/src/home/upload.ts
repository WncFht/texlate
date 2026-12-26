// upload —— Home 上传编排：客户端预检（80MB 上限 + 扩展名白名单，早于
// XHR 失败给出本地错）→ 单件/批量顺序提交（.share.zip 是社区缓存包走
// share/import 自描述包，其余 api.upload）→ XHR 进度回调喂 upPct。
// 401/auth_required 走 setAuthErr 富错误面；批量仅在至少 1 件成功时才清临时 key。

import { createSignal } from "solid-js";
import {
    api,
    ApiError,
    apiErrText,
    type TranslateResponse,
    type UploadProgress,
} from "../api/client";
import { colonJoin, listJoin, t } from "../i18n";
import type { HomeOptions, UploadFields } from "./options";

export const MAX_UPLOAD_BYTES = 80 * 1024 * 1024;
export const UPLOAD_EXTS = [
    "pdf",
    "tex",
    "tar",
    "gz",
    "tgz",
    "zip",
    "docx",
    "epub",
];
const UPLOAD_EXT = new RegExp(`\\.(${UPLOAD_EXTS.join("|")})$`, "i");

export function precheckUpload(f: File): string | null {
    if (f.size > MAX_UPLOAD_BYTES) return t.home.uploadTooBig;
    if (!UPLOAD_EXT.test(f.name)) return t.home.uploadBadExt;
    return null;
}

type RunResult =
    | { res: TranslateResponse }
    | { authErr: string }
    | { err: string };

const isAuthErr = (e: unknown): e is ApiError =>
    e instanceof ApiError &&
    (e.code === "auth_required" || e.status === 401);

export function createHomeUpload(deps: {
    busy(): boolean;
    setBusy(v: boolean): void;
    setError(v: string): void;
    setAuthErr?(v: string | null): void;
    alive(): boolean;
    options: HomeOptions;
    onResult(res: TranslateResponse): void;
    onBatchDone(): void;
}) {
    const [uploading, setUploading] = createSignal(false);
    const [upPct, setUpPct] = createSignal(-1);

    const onUpProgress: UploadProgress = (loaded, total) =>
        setUpPct(Math.min(100, Math.round((loaded / total) * 100)));

    const uploadOne = (
        f: File,
        snap: UploadFields,
        onProgress: UploadProgress,
    ) => {
        const { o, upOpts, main, byok } = snap;
        if (f.name.toLowerCase().endsWith(".share.zip")) {
            return api.shareImport(f, upOpts, byok, onProgress);
        }
        const fields = {
            model: o.model,
            target_lang: o.target_lang,
            main: main || undefined,
            options: upOpts,
        };
        return api.upload(f, fields, byok, onProgress);
    };

    const runOne = async (f: File, snap: UploadFields): Promise<RunResult> => {
        const bad = precheckUpload(f);
        if (bad) return { err: colonJoin(f.name, bad) };
        deps.setError("");
        deps.setAuthErr?.(null);
        deps.setBusy(true);
        setUploading(true);
        setUpPct(-1);
        try {
            return { res: await uploadOne(f, snap, onUpProgress) };
        } catch (e) {
            if (isAuthErr(e)) return { authErr: apiErrText(e) };
            return { err: colonJoin(f.name, apiErrText(e)) };
        } finally {
            deps.setBusy(false);
            setUploading(false);
        }
    };

    const upload = async (file: File) => {
        if (deps.busy()) return;
        const r = await runOne(file, deps.options.uploadFields());
        if (!deps.alive()) return;
        if ("authErr" in r) {
            deps.setAuthErr?.(r.authErr);
            return;
        }
        if ("err" in r) {
            deps.setError(r.err);
            return;
        }
        deps.options.clearKey();
        deps.onResult(r.res);
    };

    const uploadBatch = async (files: File[]) => {
        if (deps.busy()) return;
        if (files.length === 1) {
            await upload(files[0]);
            return;
        }
        const errs: string[] = [];
        let authErr: string | null = null;
        let anyOk = false;
        const snap = deps.options.uploadFields();
        for (const f of files) {
            const r = await runOne(f, snap);
            if ("res" in r) {
                anyOk = true;
            } else if ("authErr" in r) {
                authErr = r.authErr;
                errs.push(colonJoin(f.name, r.authErr));
            } else {
                errs.push(r.err);
            }
            if (!deps.alive()) return;
        }
        if (anyOk) deps.options.clearKey();
        if (authErr) deps.setAuthErr?.(authErr);
        else if (errs.length) deps.setError(listJoin(errs, "semi"));
        deps.onBatchDone();
    };

    return { uploading, upPct, upload, uploadBatch };
}

export type HomeUpload = ReturnType<typeof createHomeUpload>;
