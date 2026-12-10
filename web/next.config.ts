import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-contained server in .next/standalone for a small Docker image.
  output: "standalone",
  // Browser tests run their own dev server next to a started Tally: a build directory of their own.
  distDir: process.env.TALLY_WEB_DIST_DIR || ".next",
  poweredByHeader: false,
  devIndicators: false, // the dev badge covers the bottom of the sidebar
};

export default nextConfig;
