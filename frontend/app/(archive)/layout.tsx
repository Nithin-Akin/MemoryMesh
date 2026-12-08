import ProtectedWorkspace from "@/components/ProtectedWorkspace";

export default function ArchiveLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <ProtectedWorkspace>{children}</ProtectedWorkspace>;
}
