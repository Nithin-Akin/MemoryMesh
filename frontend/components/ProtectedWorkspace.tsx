"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ReactNode, useEffect, useState } from "react";
import { useAuth } from "@/lib/auth/AuthProvider";
import { humanizeIdentifier } from "@/lib/display.mjs";

const navigation = [
  { number: "01", label: "Archive", href: "/" },
  { number: "02", label: "New entry", href: "/new-entry" },
  { number: "03", label: "Ask", href: "/ask" },
  { number: "04", label: "Index", href: "/index" },
  { number: "05", label: "Chronology", href: "/chronology" },
  { number: "06", label: "Review cases", href: "/discrepancies" },
];

export default function ProtectedWorkspace({ children }: { children: ReactNode }) {
  const { user, ready, authenticated, logout } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    if (ready && !authenticated) router.replace("/login");
  }, [ready, authenticated, router]);

  if (!ready || !authenticated) {
    return <main className="gate-screen"><span className="eyebrow">MemoryMesh · Archive</span><p className="gate-copy">Preparing your archive…</p></main>;
  }

  return (
    <div className="workspace">
      <header className="mobile-header">
        <Link href="/" className="wordmark"><span className="wordmark-mark">M</span> MemoryMesh</Link>
        <button className="menu-toggle" aria-expanded={menuOpen} aria-controls="mobile-navigation" onClick={() => setMenuOpen((open) => !open)}>
          {menuOpen ? "Close menu" : "Menu"}
        </button>
      </header>
      <aside className="index-rail">
        <Link href="/" className="wordmark"><span className="wordmark-mark">M</span><span>Memory<br />Mesh</span></Link>
        <div className="rail-rule" />
        <p className="rail-caption">A living record<br />of what matters.</p>
        <nav aria-label="Archive sections" className="rail-nav">
          {navigation.map((item) => {
            const active = pathname === item.href || (item.href !== "/" && pathname.startsWith(item.href));
            return <Link key={item.href} href={item.href} onClick={() => setMenuOpen(false)} aria-current={active ? "page" : undefined} className={`nav-link ${active ? "is-active" : ""}`}><span className="nav-number">{item.number}</span><span>{item.label}</span></Link>;
          })}
        </nav>
        <div className="rail-bottom">
          <span className="eyebrow">Archive</span>
          <span className="tenant-name">{user?.tenant_slug ?? "Current archive"}</span>
          <span className="eyebrow rail-account-label">Signed in as</span>
          <span className="account-email">{user?.email}</span>
          <button className="text-button logout-button" onClick={() => { logout(); router.replace("/login"); }}>Sign out <span aria-hidden="true">↗</span></button>
        </div>
      </aside>
      {menuOpen && <nav id="mobile-navigation" className="mobile-nav" aria-label="Archive sections">
        {navigation.map((item) => <Link key={item.href} href={item.href} onClick={() => setMenuOpen(false)}><span>{item.number}</span>{item.label}</Link>)}
        <button onClick={() => { logout(); router.replace("/login"); }}>Sign out</button>
      </nav>}
      <main className="main-column">
        <div className="page-topline"><span>The Memory Archive</span><span>{humanizeIdentifier(user?.role)} <i className="status-dot" aria-hidden="true" /></span></div>
        {children}
        <footer className="page-footer"><span>MemoryMesh · 2026</span><span>Every answer has a history.</span><span>Your private archive</span></footer>
      </main>
    </div>
  );
}
