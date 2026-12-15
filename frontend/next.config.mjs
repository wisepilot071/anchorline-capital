/** API calls go to the same origin (/api/*) and are proxied server-side to the backend, so no
 * backend URL, key or secret is ever embedded in browser code. */
const API = process.env.API_INTERNAL_URL || "http://localhost:8000";

export default {
  output: "standalone",
  reactStrictMode: true,
  poweredByHeader: false,
  async rewrites() {
    if (process.env.VERCEL && !process.env.API_INTERNAL_URL) return [];
    return { beforeFiles: [{ source: "/api/:path*", destination: `${API}/api/:path*` }], afterFiles: [], fallback: [] };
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
