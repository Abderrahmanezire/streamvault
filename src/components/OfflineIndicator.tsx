import {useEffect, useState} from 'react';
import {WifiOff} from 'lucide-react';

export function OfflineIndicator() {
  const [offline, setOffline] = useState(!navigator.onLine);

  useEffect(() => {
    const goOffline = () => setOffline(true);
    const goOnline = () => setOffline(false);
    window.addEventListener('offline', goOffline);
    window.addEventListener('online', goOnline);
    return () => {
      window.removeEventListener('offline', goOffline);
      window.removeEventListener('online', goOnline);
    };
  }, []);

  if (!offline) return null;

  return (
    <div
      role="status"
      className="fixed bottom-4 left-1/2 z-50 flex -translate-x-1/2 items-center gap-2 rounded-[4px] border border-[#e09f3e]/40 bg-[#1b1b19] px-4 py-2 text-xs font-medium text-[#edeae2] shadow-lg"
    >
      <WifiOff className="h-3.5 w-3.5 text-[#e09f3e]" aria-hidden="true" />
      <span>Offline mode — cached shell available</span>
    </div>
  );
}
