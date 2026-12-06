import React, { useState } from 'react';

export default function LegislativeContext({ title, dossierRef }) {
  const [ouvert, setOuvert] = useState(false);

  if (!title) return null;

  return (
    <div className="group relative max-w-full">
      <button
        type="button"
        onClick={() => setOuvert((v) => !v)}
        aria-expanded={ouvert}
        title={title}
        className="w-full min-h-[44px] touch-manipulation text-left text-xs text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-50 dark:hover:bg-slate-700/60 rounded px-3 py-2 flex items-start justify-between gap-2 transition-colors"
      >
        <span className={ouvert ? 'break-words' : 'line-clamp-1 break-words'}>
          <span className="font-semibold text-slate-700 dark:text-slate-200 mr-1">
            {dossierRef || 'Texte'} :
          </span>
          {title}
        </span>
        <span className={`shrink-0 text-slate-400 transition-transform ${ouvert ? 'rotate-180' : ''}`} aria-hidden="true">
          ▾
        </span>
      </button>

      {/* Info-bulle au survol uniquement sur appareils à pointeur (désactivée si déjà déplié) */}
      {!ouvert && (
        <div className="pointer-events-none hidden [@media(hover:hover)]:block absolute z-50 opacity-0 group-hover:opacity-100 transition-opacity duration-200 bottom-full left-0 mb-2 w-max max-w-[min(20rem,calc(100vw-2rem))] bg-slate-900 text-white text-xs rounded shadow-lg p-2">
          {title}
          <div className="absolute top-full left-4 -mt-[1px] border-4 border-transparent border-t-slate-900" />
        </div>
      )}
    </div>
  );
}
