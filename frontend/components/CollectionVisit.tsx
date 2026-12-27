"use client";

import { useEffect, useRef } from "react";
import type { CollectionSlug } from "@/lib/collectionSlugs";
import { countFunnel } from "@/lib/funnel";

export default function CollectionVisit({ slug }: { slug: CollectionSlug }) {
  const counted = useRef<CollectionSlug | null>(null);
  useEffect(() => {
    if (counted.current === slug) return;
    counted.current = slug;
    countFunnel("collection_visit", slug);
  }, [slug]);
  return null;
}
