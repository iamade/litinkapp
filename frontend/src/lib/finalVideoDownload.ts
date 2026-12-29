// src/lib/finalVideoDownload.ts
// KAN-540: the finished video is only ever fetched through the backend's merge
// download route (`GET /merge/{merge_id}/download`). That route streams the file
// with Content-Disposition: attachment and enforces the plan check, the daily
// download count and the watermark rule itself. Never link to a raw storage URL.
import { API_BASE_URL } from "./api";
import { userService } from "../services/userService";

export type FinalVideoDownloadOutcome =
  | { status: "started"; url: string; mergeId: string }
  | { status: "pending"; mergeStatus?: string | null }
  | { status: "missing-merge" }
  | { status: "no-generation" }
  | { status: "denied"; message: string }
  | { status: "error"; message: string };

export interface DownloadFinalVideoOptions {
  videoGenerationId?: string | null;
  /** Only true when the plan allows the clean version (never for Free tier). */
  removeWatermark?: boolean;
  filename?: string;
}

function triggerBlobDownload(blob: Blob, filename: string) {
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = filename;
  link.rel = "noopener";
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  // Revoke once the browser has had a chance to start the transfer.
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 10000);
}

export async function downloadFinalVideo(
  options: DownloadFinalVideoOptions
): Promise<FinalVideoDownloadOutcome> {
  const { videoGenerationId, removeWatermark = false, filename } = options;

  if (!videoGenerationId) {
    return { status: "no-generation" };
  }

  let mergeStatus;
  try {
    mergeStatus = await userService.getLatestMergeForGeneration(videoGenerationId);
  } catch (error) {
    return {
      status: "error",
      message: error instanceof Error ? error.message : "Could not read the merge status.",
    };
  }

  if (!mergeStatus?.is_completed) {
    return { status: "pending", mergeStatus: mergeStatus?.merge_status ?? null };
  }

  const mergeId = mergeStatus.merge_operation_id;
  if (!mergeId) {
    return { status: "missing-merge" };
  }

  const path = userService.getFinalVideoDownloadUrl(mergeId, removeWatermark === true);
  const url = path.startsWith("http") ? path : `${API_BASE_URL}${path}`;

  // Fetch (not navigate) so the auth cookie is sent and a 403 can be reported
  // as a message instead of a broken page.
  let response: Response;
  try {
    response = await fetch(url, { method: "GET", credentials: "include" });
  } catch {
    return { status: "error", message: "Could not reach the download service." };
  }

  if (!response.ok) {
    let message = "The download was refused.";
    try {
      const payload = await response.json();
      if (payload && typeof payload.detail === "string") message = payload.detail;
    } catch {
      // Non-JSON error body: keep the generic message.
    }
    return { status: "denied", message };
  }

  const blob = await response.blob();
  triggerBlobDownload(blob, filename || `final-video-${videoGenerationId}.mp4`);

  return { status: "started", url, mergeId };
}
