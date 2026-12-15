/** API calls go to the same origin (/api/*) and are proxied server-side to the backend, so no
 * backend URL, key or secret is ever embedded in browser code. */
const configuredAPI = process.env.API_INTERNAL_URL?.trim();
if (process.env.VERCEL === "1" && !configuredAPI) {
  throw new Error("API_INTERNAL_URL is required on Vercel. Configure the deployed HTTPS FastAPI origin before building.");
}
const apiURL = new URL(configuredAPI || "http://localhost:8000");
if (!["http:", "https:"].includes(apiURL.protocol) || apiURL.username || apiURL.password || apiURL.search || apiURL.hash || apiURL.pathname !== "/") {
  throw new Error("API_INTERNAL_URL must be an HTTP(S) origin without credentials, path, query or fragment.");
}
if (process.env.VERCEL === "1" && (apiURL.protocol !== "https:" || ["localhost", "127.0.0.1", "[::1]", "0.0.0.0"].includes(apiURL.hostname))) {
  throw new Error("Vercel requires a reachable HTTPS backend origin, not localhost.");
}
const API = apiURL.origin;

export default {
  output: "standalone",
  reactStrictMode: true,
  poweredByHeader: false,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API}/api/:path*` }];
  },
  async headers() {
    return [{
      source: "/:path*",
      headers: [
        { key: "X-Frame-Options", value: "DENY" },
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Referrer-Policy", value: "no-referrer" },
        { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
      ],
    }];
  },
};
