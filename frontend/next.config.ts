import path from "path";
import { initOpenNextCloudflareForDev } from "@opennextjs/cloudflare";
import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER } from "next/constants";
import { parseStaticAssetOrigin } from "./lib/staticAssetOrigin";

function httpOrigin(value: string | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.origin : null;
  } catch {
    return null;
  }
}

function reportOnlyPolicy(assetOrigin?: string): string {
  const api = httpOrigin(process.env.NEXT_PUBLIC_API_URL) ?? "http://localhost:8000";
  const supabase = httpOrigin(process.env.NEXT_PUBLIC_SUPABASE_URL);
  const logos = httpOrigin(process.env.LOGO_PUBLIC_BASE_URL);
  const checkout = "https://checkout.razorpay.com";
  const razorpayApi = "https://api.razorpay.com";
  const scripts = [checkout, "https://static.cloudflareinsights.com"];
  const connections = [api, supabase, razorpayApi, "https://cloudflareinsights.com"];
  const images = [
    "data:", logos, supabase, "https://www.google.com", "https://t2.gstatic.com", "https://*.gstatic.com",
    "https://lh3.googleusercontent.com", "https://avatars.githubusercontent.com",
  ];
  const assetSource = assetOrigin ? ` ${assetOrigin}` : "";

  return [
    "default-src 'self'",
    // ISR serves shared HTML without per-request nonces, so inline boot scripts
    // must still run. On enforcement this blocks scripts from unexpected hosts.
    `script-src 'self' 'unsafe-inline' ${scripts.join(" ")}${assetSource}`,
    `worker-src 'self'${assetOrigin ? " blob:" : ""}`,
    `connect-src 'self' ${connections.filter(Boolean).join(" ")}`,
    `img-src 'self' ${images.filter(Boolean).join(" ")}${assetSource}`,
    `style-src 'self' 'unsafe-inline'${assetSource}`,
    `font-src 'self'${assetSource}`,
    `frame-src 'self' ${checkout} ${razorpayApi}`,
    `form-action 'self' ${checkout} ${razorpayApi}`,
    `report-uri ${api}/csp-report`,
  ].join("; ");
}

const nextConfig = (assetOrigin?: string): NextConfig => ({
  // An unrelated package-lock.json elsewhere on this machine was confusing
  // Turbopack's auto-detected workspace root. This repo's frontend/ is the
  // actual root.
  turbopack: {
    root: path.join(__dirname),
  },
  ...(assetOrigin && { assetPrefix: assetOrigin }),
  // Dynamic pages otherwise stream metadata into <body> for some user agents,
  // and the CDN serves the first cached variant to everyone. Keep title,
  // canonical and Open Graph tags in <head> for every user agent.
  htmlLimitedBots: /.*/,
  // Page 1 of a paginated segment is the base path, and these rules are what
  // actually enforce that. The `redirect()` call in each page/[n] component does
  // NOT fire for these routes once they are ISR-prerendered - verified in
  // production, where /jobs/page/1 rendered the not-found page with a 200 while
  // /companies/:slug/page/1 correctly returned 308 purely because of the rule
  // below. Adding a landing page means adding its rule here too.
  // SEC-03. Only directives that cannot break a page are enforced. A full
  // script-src policy would need per-request nonces, which turns every
  // ISR-cached page dynamic, so it is deliberately absent.
  // `form-action` is left out because Razorpay's checkout may post from this
  // origin.
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          {
            key: "Content-Security-Policy",
            value: "frame-ancestors 'none'; base-uri 'self'; object-src 'none'",
          },
          { key: "Content-Security-Policy-Report-Only", value: reportOnlyPolicy(assetOrigin) },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          {
            key: "Permissions-Policy",
            value: "camera=(), microphone=(), geolocation=(), browsing-topics=()",
          },
          // Cloudflare Early Hints repeats this header while the page is being prepared, so the
          // connection is open before the CSS is needed. Fonts need the crossorigin one.
          ...(assetOrigin
            ? [{ key: "Link", value: `<${assetOrigin}>; rel=preconnect, <${assetOrigin}>; rel=preconnect; crossorigin` }]
            : []),
          {
            key: "X-Aspirova-Release",
            value: process.env.ASPIROVA_RELEASE_SHA || "dev",
          },
        ],
      },
    ];
  },
  async redirects() {
    return [
      {
        source: "/companies/:slug/page/1",
        destination: "/companies/:slug",
        permanent: true,
      },
      {
        source: "/jobs/page/1",
        destination: "/jobs",
        permanent: true,
      },
      {
        source: "/companies/page/1",
        destination: "/companies",
        permanent: true,
      },
      {
        source: "/companies/page/0",
        destination: "/companies",
        permanent: true,
      },
      {
        source: "/internships/page/1",
        destination: "/internships",
        permanent: true,
      },
      {
        source: "/remote/page/1",
        destination: "/remote",
        permanent: true,
      },
      {
        source: "/scholarships/page/1",
        destination: "/scholarships",
        permanent: true,
      },
    ];
  },
});

export default function config(phase: string): NextConfig {
  if (phase === PHASE_DEVELOPMENT_SERVER) {
    void initOpenNextCloudflareForDev();
    return nextConfig();
  }
  return nextConfig(parseStaticAssetOrigin(process.env.STATIC_ASSET_ORIGIN));
}
