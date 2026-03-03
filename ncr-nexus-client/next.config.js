/** @type {import('next').NextConfig} */
const nextConfig = {
    output: "standalone",
    experimental: {
        serverComponentsExternalPackages: [],
    },
    // Allow MapTiler + local API requests from the browser
    async headers() {
        return [
            {
                source: "/(.*)",
                headers: [
                    { key: "Cross-Origin-Embedder-Policy", value: "unsafe-none" },
                ],
            },
        ];
    },
};

module.exports = nextConfig;
