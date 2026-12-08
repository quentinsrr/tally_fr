import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-contained server in .next/standalone for a small Docker image.
  output: "standalone",
  poweredByHeader: false,
  devIndicators: false, // the dev badge covers the bottom of the sidebar
};

export default nextConfig;
