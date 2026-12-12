import axios from "axios";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL || "";
export const API = `${BACKEND_URL}/api`;
export { BACKEND_URL };

export const api = axios.create({
  baseURL: API,
  withCredentials: true,
});

export function formatApiError(detail) {
  if (detail == null) return "Something went wrong. Please try again.";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((e) => (e && typeof e.msg === "string" ? e.msg : JSON.stringify(e)))
      .filter(Boolean)
      .join(" ");
  }
  if (detail && typeof detail.msg === "string") return detail.msg;
  // Object details (e.g. { message, issues }) used to render as "[object Object]".
  if (detail && typeof detail.message === "string") {
    return detail.issues ? detail.message + ": " + detail.issues.join(" · ") : detail.message;
  }
  if (Array.isArray(detail?.issues)) {
    return detail.issues.join(" · ");
  }
  return String(detail);
}
