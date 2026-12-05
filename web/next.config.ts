import type { NextConfig } from "next";

// The browser talks only to this app's origin; /api is forwarded to the platform API.
// Same origin means the session cookie stays httpOnly + SameSite=Lax and CORS isn't needed.
// Hosted, the reverse proxy sends /api straight to the API, so this rewrite is only used in
// development (API_ORIGIN is read when the app is built).
const API_ORIGIN = process.env.API_ORIGIN ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  // A self-contained server for the container image (web/Dockerfile).
  output: "standalone",
  poweredByHeader: false,
  productionBrowserSourceMaps: false,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_ORIGIN}/api/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), geolocation=(), microphone=(self)" },
        ],
      },
    ];
  },
};

export default nextConfig;
