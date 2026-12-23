<script>
  import { labelOf } from '../lib/research.js';

  // A link to one source.
  let { source, lang } = $props();
</script>

<a href={source.href} target="_blank" rel="noopener noreferrer"><bdi>{labelOf(source, lang)}</bdi></a>
