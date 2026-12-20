import {Download} from 'lucide-react';
import {usePWAInstall} from '../hooks/usePWAInstall';

export function PWAInstallButton() {
  const {canInstall, install} = usePWAInstall();
  if (!canInstall) return null;

  return (
    <button
      type="button"
      onClick={() => void install()}
      className="inline-flex min-h-[40px] shrink-0 items-center justify-center gap-1.5 rounded-[4px] border border-[#e09f3e]/40 bg-[#1b1b19] px-3 py-2 text-xs font-semibold whitespace-nowrap text-[#e09f3e] transition-colors hover:bg-[#e09f3e]/14 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#e09f3e]"
    >
      <Download className="h-3.5 w-3.5" aria-hidden="true" />
      <span>Install App</span>
    </button>
  );
}
