import type { ReactNode } from "react";

export default function ScholarshipsLayout({ children }: { children: ReactNode }) {
  return (
    <div className="[@media(max-width:320px)]:relative [@media(max-width:320px)]:overflow-x-clip">
      {children}
    </div>
  );
}
