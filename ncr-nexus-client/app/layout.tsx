import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
    title: "NCR-Nexus | Twin-City Causal Traffic Brain",
    description:
        "Predictive causal traffic simulation sandbox for Noida and Ghaziabad. " +
        "God Mode interventions — close roads, model spillover, detect future bottlenecks.",
    keywords: ["traffic simulation", "Noida", "Ghaziabad", "NCR", "bottleneck detection"],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
    return (
        <html lang="en">
            <head>
                <meta name="viewport" content="width=device-width, initial-scale=1" />
                <link rel="icon" href="/favicon.ico" />
            </head>
            <body>{children}</body>
        </html>
    );
}
