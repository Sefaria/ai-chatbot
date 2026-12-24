<script>
  // Lucide paths, inline as in ResearchIcon
  const PATHS = {
    words: 'M4 7V4h16v3M12 4v16M9 20h6',
    meaning: 'M2 9c3-5 7 5 10 0s7 5 10 0M2 16c3-5 7 5 10 0s7 5 10 0',
    topic: 'M12.6 2.6A2 2 0 0 0 11.2 2H4a2 2 0 0 0-2 2v7.2a2 2 0 0 0 .6 1.4l8.7 8.7a2.4 2.4 0 0 0 3.4 0l6.6-6.6a2.4 2.4 0 0 0 0-3.4ZM7 7h.01',
    dictionary: 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20V2H6.5A2.5 2.5 0 0 0 4 4.5ZM4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5',
    contents: 'M3 5h8M7 5v14M7 12h5M7 19h5M15 12h6M15 19h6',
    links: 'M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7',
    cited: 'M20 6 9 17l-5-5',
    notcited: 'M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12ZM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z',
    nothing: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20ZM8 12h8',
    failed: 'M18 6 6 18M6 6l12 12',
    close: 'M18 6 6 18M6 6l12 12',
    down: 'm6 9 6 6 6-6',
    full: 'm21 21-6-6m6 6v-4.8m0 4.8h-4.8M3 16.2V21m0 0h4.8M3 21l6-6M21 7.8V3m0 0h-4.8M21 3l-6 6M3 7.8V3m0 0h4.8M3 3l6 6',
    exit: 'M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7',
    plus: 'M12 5v14M5 12h14',
    minus: 'M5 12h14',
    fit: 'M3 8V3h5M16 3h5v5M21 16v5h-5M8 21H3v-5M9 9h6v6H9Z',
    download: 'M12 3v12m0 0 5-5m-5 5-5-5M4 21h16',
    document: 'M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7ZM14 2v5h6M8 13h8M8 17h6',
    map: 'M5 3v12M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM15 6a9 9 0 0 0-9 9'
  };

  let { name, size = 14 } = $props();
</script>

<svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d={PATHS[name]} /></svg>

<style>svg { flex: none; }</style>
