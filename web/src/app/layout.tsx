import type { Metadata } from "next";

import "./globals.css";
import { Runs } from "@/components/Runs";
import { PerDatabase, Session } from "@/components/Session";
import { Sidebar } from "@/components/Sidebar";
import { LanguageProvider } from "@/lib/i18n";

export const metadata: Metadata = {
  title: "Tally - interrogez votre base en langage courant",
  description: "SQL vérifié, graphique et réponse citant les vrais chiffres, par un agent d'analyse en lecture seule.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="fr" className="h-full antialiased">
      <body className="flex min-h-full text-zinc-900">
        <LanguageProvider>
          <Session>
            <Runs>
              <PerDatabase>
                <Sidebar />
                <main className="min-w-0 flex-1">{children}</main>
              </PerDatabase>
            </Runs>
          </Session>
        </LanguageProvider>
      </body>
    </html>
  );
}
