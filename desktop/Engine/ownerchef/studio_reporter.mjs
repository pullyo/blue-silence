// Never parse log messages as test evidence. Only count runner events.
export default async function* summaries(events) {
  const failures = new Map()
  for await (const {type, data} of events) {
    if (type === 'test:fail' && data.entryFile) {
      const entry = failures.get(data.entryFile) ?? []
      entry.push(data.details?.error?.cause?.code === 'ERR_ASSERTION')
      failures.set(data.entryFile, entry)
    }
    if (type === 'test:summary' && data.file) {
      const entry = failures.get(data.file) ?? []
      const assertions = entry.length > 0 && entry.length === data.counts.failed && entry.every(Boolean)
      yield JSON.stringify({file:data.file, ok:data.success, counts:data.counts, assertions}) + '\n'
    }
  }
}
