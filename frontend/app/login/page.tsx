"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthProvider";

export default function LoginPage() {
  const { login, ready, authenticated } = useAuth();
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [tenantSlug, setTenantSlug] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => { if (ready && authenticated) router.replace("/"); }, [ready, authenticated, router]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      await login(email, password, tenantSlug);
      router.replace("/");
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.detail : "Sign in could not be completed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-page">
      <div className="login-header"><Link href="/" className="wordmark"><span className="wordmark-mark">M</span> MemoryMesh</Link><span className="eyebrow">A private memory archive</span></div>
      <section className="login-grid">
        <div className="login-intro">
          <span className="eyebrow">Your archive</span>
          <h1>What stays<br /><em>with you.</em></h1>
          <p>A private record of the things you’ve learned, said, and changed your mind about.</p>
          <div className="login-footnote"><span className="footnote-mark">✳</span><span>Memory, with its sources attached.</span></div>
        </div>
        <form className="login-form" onSubmit={submit}>
          <div className="section-kicker"><span>01 — Sign in</span><span>Secure access</span></div>
          <label className="field-label" htmlFor="tenant">Archive slug</label>
          <input id="tenant" autoComplete="organization" value={tenantSlug} onChange={(event) => setTenantSlug(event.target.value)} placeholder="Your tenant slug" required />
          <label className="field-label" htmlFor="email">Email address</label>
          <input id="email" type="email" autoComplete="username" value={email} onChange={(event) => setEmail(event.target.value)} required />
          <label className="field-label" htmlFor="password">Password</label>
          <input id="password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required />
          {error && <p className="form-error" role="alert">{error}</p>}
          <button className="button button-dark login-submit" type="submit" disabled={busy}>{busy ? "Opening archive…" : "Enter the archive"}<span aria-hidden="true">↗</span></button>
          <p className="form-note">Your access is resolved by your account’s active tenant membership.</p>
        </form>
      </section>
      <div className="login-bottomline"><span>Private by design</span><span>Your sign-in stays in this browser tab</span></div>
    </main>
  );
}
