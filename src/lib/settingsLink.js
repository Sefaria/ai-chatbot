// Link to the Library Assistant settings page, carrying where to come back to as `from`
// (the current path and query). Without a window there is no return address, so no `from`.
// `source` says which link it was, for the settings page's analytics (flow_started's source): personalization_toast,
// personalization_menu_item or disable_assistant_menu_item.
export function settingsHref(hash = '', source = '') {
  const base = '/settings/library-assistant';
  const params = [];
  if (typeof window !== 'undefined' && window.location) {
    params.push(`from=${encodeURIComponent(window.location.pathname + window.location.search)}`);
  }
  if (source) params.push(`source=${encodeURIComponent(source)}`);
  const query = params.length ? `?${params.join('&')}` : '';
  return `${base}${query}${hash ? `#${hash}` : ''}`;
}
