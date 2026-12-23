"use client";

// Where HubSpot returns after the approval. BRAND.md: "Data States and Evidence".

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import { Notice, Page, errorText } from "@/components/ui";
import { finishConnection } from "@/lib/api/settings";
import { useSession } from "@/lib/hooks/useLive";

function FinishConnection() {
  const params = useSearchParams();
  const router = useRouter();
  const { token } = useSession();
  const [problem, setProblem] = useState<string | null>(null);
  const isSent = useRef(false); // a code works only once

  useEffect(() => {
    if (!token || isSent.current) return;
    isSent.current = true;
    const code = params.get("code");
    const state = params.get("state");
    if (!code || !state) {
      setProblem("HubSpot did not approve the connection.");
      return;
    }
    finishConnection({ code, state }, token)
      .then(() => router.replace("/settings"))
      .catch((e: unknown) => setProblem(errorText(e)));
  }, [params, router, token]);

  return problem ? (
    <Notice tone="error" title="HubSpot is not connected">
      {problem} <Link href="/settings">Back to settings →</Link>
    </Notice>
  ) : (
    <Notice tone="info" title="Connecting HubSpot…" />
  );
}

export default function HubSpotCallbackPage() {
  return (
    <Page nav="Connections" title="HubSpot" accent="connection">
      <Suspense>
        <FinishConnection />
      </Suspense>
    </Page>
  );
}
