export async function fetchAllPages(fetcher, pageSize = 500) {
  const first = await fetcher({ page: 1, page_size: pageSize })
  const total = Number(first?.total) || 0
  const pageCount = Math.ceil(total / pageSize)
  if (pageCount <= 1) return first?.items || []

  const rest = await Promise.all(
    Array.from({ length: pageCount - 1 }, (_, i) =>
      fetcher({ page: i + 2, page_size: pageSize })
    )
  )
  return [first, ...rest].flatMap((res) => res?.items || [])
}
