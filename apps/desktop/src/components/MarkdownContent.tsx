import { Fragment, memo, type ReactNode } from 'react'
import {
  CodeBlock as ChatCodeBlock,
  CodeBlockActions,
  CodeBlockContent,
  CodeBlockCopyButton,
  CodeBlockHeader,
  CodeBlockTitle,
} from './ui/chat'

interface MarkdownContentProps {
  content: string
  className?: string
}

function isSafeHref(rawUrl: string): boolean {
  const trimmed = rawUrl.trim()
  if (!trimmed) return false
  try {
    const parsed = new URL(trimmed)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' || parsed.protocol === 'mailto:'
  } catch {
    return false
  }
}

function trimTrailingUrlPunctuation(raw: string): { url: string; trailing: string } {
  let url = raw
  let trailing = ''
  while (url.length > 0 && /[.,;:!?]/.test(url[url.length - 1])) {
    trailing = url[url.length - 1] + trailing
    url = url.slice(0, -1)
  }
  while (
    url.endsWith(')') &&
    (url.match(/\(/g)?.length ?? 0) < (url.match(/\)/g)?.length ?? 0)
  ) {
    trailing = ')' + trailing
    url = url.slice(0, -1)
  }
  return { url, trailing }
}

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = []
  const pattern =
    /`([^`\n]+)`|\[([^\]\n]+)\]\(([^)\s]+)\)|\*\*\*([^*\n]+)\*\*\*|\*\*([^*\n]+)\*\*|(?<=^|[\s([{"'])__([^_\n]+?)__(?=$|[\s.,;:!?)}\]"'])|~~([^~\n]+)~~|\*([^*\n]+)\*|(?<=^|[\s([{"'])_([^_\n]+?)_(?=$|[\s.,;:!?)}\]"'])|(https?:\/\/[^\s<>]+)/g

  let lastIndex = 0
  let match: RegExpExecArray | null
  let tokenIdx = 0

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index))
    }

    const key = `${keyPrefix}-${tokenIdx++}`
    if (match[1] !== undefined) {
      nodes.push(
        <code
          key={key}
          className="font-mono not-italic text-[12px] mx-0.5 px-1.5 py-0.5 rounded bg-secondary text-foreground border border-border align-baseline"
        >
          {match[1]}
        </code>,
      )
    } else if (match[2] !== undefined && match[3] !== undefined) {
      const linkText = match[2]
      const href = match[3].trim()
      if (isSafeHref(href)) {
        nodes.push(
          <a
            key={key}
            href={href}
            target="_blank"
            rel="noopener noreferrer"
            className="text-accent underline decoration-accent/40 underline-offset-2 hover:text-[#f8c35c] transition-colors break-words"
          >
            {renderInline(linkText, `${key}-lbl`)}
          </a>,
        )
      } else {
        nodes.push(
          <span key={key} className="text-secondary-foreground">
            {linkText}
          </span>,
        )
      }
    } else if (match[4] !== undefined) {
      nodes.push(
        <strong key={key} className="font-semibold italic text-foreground">
          {renderInline(match[4], `${key}-bi`)}
        </strong>,
      )
    } else if (match[5] !== undefined || match[6] !== undefined) {
      nodes.push(
        <strong key={key} className="font-semibold text-foreground">
          {renderInline(match[5] ?? match[6], `${key}-b`)}
        </strong>,
      )
    } else if (match[7] !== undefined) {
      nodes.push(
        <del key={key} className="text-muted-foreground line-through">
          {renderInline(match[7], `${key}-del`)}
        </del>,
      )
    } else if (match[8] !== undefined || match[9] !== undefined) {
      nodes.push(
        <em key={key} className="italic text-foreground">
          {renderInline(match[8] ?? match[9], `${key}-em`)}
        </em>,
      )
    } else if (match[10] !== undefined) {
      const { url, trailing } = trimTrailingUrlPunctuation(match[10])
      if (isSafeHref(url)) {
        nodes.push(
          <Fragment key={key}>
            <a
              href={url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-accent underline decoration-accent/40 underline-offset-2 hover:text-[#f8c35c] transition-colors break-all"
            >
              {url}
            </a>
            {trailing}
          </Fragment>,
        )
      } else {
        nodes.push(match[10])
      }
    }

    lastIndex = pattern.lastIndex
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex))
  }

  return nodes
}

function CodeBlock({ language, code }: { language: string; code: string }) {
  return (
    <ChatCodeBlock className="my-2">
      <CodeBlockHeader>
        <CodeBlockTitle>{language || 'text'}</CodeBlockTitle>
        <CodeBlockActions>
          <CodeBlockCopyButton value={code} aria-label="Copy code block" />
        </CodeBlockActions>
      </CodeBlockHeader>
      <CodeBlockContent>{code}</CodeBlockContent>
    </ChatCodeBlock>
  )
}

function isTableDividerLine(line: string): boolean {
  return /^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/.test(line)
}

function parseTableCells(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '')
  return trimmed.split('|').map((cell) => cell.trim())
}

function isHeading(line: string): RegExpMatchArray | null {
  return line.match(/^(#{1,4})\s+(.+)$/)
}

function isHorizontalRule(line: string): boolean {
  return /^\s*(?:---+|___+|\*\*\*+)\s*$/.test(line)
}

function isFenceStart(line: string): RegExpMatchArray | null {
  return line.match(/^\s*```(.*)$/)
}

function isBlockquoteLine(line: string): boolean {
  return /^\s*>\s?/.test(line)
}

function matchListMarker(line: string): { indent: number; ordered: boolean; number?: number; text: string } | null {
  const ordered = line.match(/^(\s*)(\d+)\.\s+(.*)$/)
  if (ordered) {
    return {
      indent: ordered[1].length,
      ordered: true,
      number: Number(ordered[2]),
      text: ordered[3],
    }
  }
  const unordered = line.match(/^(\s*)[-*+]\s+(.*)$/)
  if (unordered) {
    return {
      indent: unordered[1].length,
      ordered: false,
      text: unordered[2],
    }
  }
  return null
}

function isBlockStarter(lines: string[], idx: number): boolean {
  const line = lines[idx]
  if (!line.trim()) return true
  if (isFenceStart(line) || isHeading(line) || isHorizontalRule(line) || isBlockquoteLine(line)) return true
  if (matchListMarker(line)) return true
  if (idx + 1 < lines.length && line.includes('|') && isTableDividerLine(lines[idx + 1])) return true
  return false
}

interface ListItem {
  number?: number
  bodyLines: string[]
  subListLines: string[]
}

function parseListBlock(
  lines: string[],
  startIdx: number,
  ordered: boolean,
  baseIndent: number,
): { items: ListItem[]; nextIdx: number } {
  const items: ListItem[] = []
  let i = startIdx

  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) {
      let peek = i + 1
      while (peek < lines.length && !lines[peek].trim()) peek += 1
      const nextMarker = peek < lines.length ? matchListMarker(lines[peek]) : null
      if (nextMarker && nextMarker.indent >= baseIndent && (nextMarker.indent > baseIndent || nextMarker.ordered === ordered)) {
        i = peek
        continue
      }
      break
    }

    const marker = matchListMarker(line)
    if (marker && marker.indent <= baseIndent && marker.ordered === ordered) {
      items.push({ number: marker.number, bodyLines: [marker.text], subListLines: [] })
      i += 1
      continue
    }

    if (marker && marker.indent > baseIndent) {
      const current = items[items.length - 1]
      if (!current) break
      current.subListLines.push(line.slice(Math.min(line.length, baseIndent + 2)))
      i += 1
      continue
    }

    if (marker && marker.ordered !== ordered && marker.indent <= baseIndent) {
      break
    }

    const current = items[items.length - 1]
    if (!current) break
    const trimmed = line.trim()
    if (/^\s{2,}/.test(line) || !isBlockStarter(lines, i)) {
      if (current.subListLines.length > 0) {
        current.subListLines.push(trimmed)
      } else {
        current.bodyLines.push(trimmed)
      }
      i += 1
      continue
    }
    break
  }

  return { items, nextIdx: i }
}

function renderLinesWithBreaks(lines: string[], keyPrefix: string): ReactNode[] {
  return lines.map((line, idx) => (
    <Fragment key={`${keyPrefix}-ln-${idx}`}>
      {idx > 0 && ' '}
      {renderInline(line, `${keyPrefix}-in-${idx}`)}
    </Fragment>
  ))
}

function renderBlocks(lines: string[], keyPrefix: string): ReactNode[] {
  const blocks: ReactNode[] = []
  let i = 0
  let blockIdx = 0

  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) {
      i += 1
      continue
    }

    const bKey = `${keyPrefix}-${blockIdx++}`

    const fence = isFenceStart(line)
    if (fence) {
      const lang = fence[1].trim()
      i += 1
      const codeLines: string[] = []
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
        codeLines.push(lines[i])
        i += 1
      }
      if (i < lines.length) i += 1
      blocks.push(<CodeBlock key={bKey} language={lang} code={codeLines.join('\n')} />)
      continue
    }

    const heading = isHeading(line)
    if (heading) {
      const level = heading[1].length
      const hContent = renderInline(heading[2].trim(), bKey)
      if (level === 1) {
        blocks.push(
          <h1 key={bKey} className="text-[16px] font-medium text-foreground mt-3 first:mt-0">
            {hContent}
          </h1>,
        )
      } else if (level === 2) {
        blocks.push(
          <h2 key={bKey} className="text-[15px] font-medium text-foreground mt-2.5 first:mt-0">
            {hContent}
          </h2>,
        )
      } else if (level === 3) {
        blocks.push(
          <h3 key={bKey} className="text-[14px] font-medium text-foreground mt-2 first:mt-0">
            {hContent}
          </h3>,
        )
      } else {
        blocks.push(
          <h4 key={bKey} className="text-[13.5px] font-medium text-secondary-foreground mt-2 first:mt-0">
            {hContent}
          </h4>,
        )
      }
      i += 1
      continue
    }

    if (isHorizontalRule(line)) {
      blocks.push(<hr key={bKey} className="my-3 border-border" />)
      i += 1
      continue
    }

    if (i + 1 < lines.length && line.includes('|') && isTableDividerLine(lines[i + 1])) {
      const headers = parseTableCells(line)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(parseTableCells(lines[i]))
        i += 1
      }
      blocks.push(
        <div key={bKey} className="my-2 overflow-x-auto rounded-lg border border-border bg-sidebar">
          <table className="w-full text-left border-collapse text-[13px]">
            <thead>
              <tr className="border-b border-border bg-card">
                {headers.map((h, ci) => (
                  <th key={`${bKey}-th-${ci}`} className="px-3 py-2 font-medium text-foreground">
                    {renderInline(h, `${bKey}-th-${ci}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {rows.map((row, ri) => (
                <tr key={`${bKey}-tr-${ri}`} className="hover:bg-secondary/40">
                  {headers.map((_, ci) => (
                    <td key={`${bKey}-td-${ri}-${ci}`} className="px-3 py-2 text-secondary-foreground align-top">
                      {renderInline(row[ci] ?? '', `${bKey}-td-${ri}-${ci}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      )
      continue
    }

    if (isBlockquoteLine(line)) {
      const quoteLines: string[] = []
      while (i < lines.length && isBlockquoteLine(lines[i])) {
        quoteLines.push(lines[i].replace(/^\s*>\s?/, ''))
        i += 1
      }
      blocks.push(
        <blockquote
          key={bKey}
          className="my-2 border-l-2 border-accent/50 pl-3.5 py-1 text-secondary-foreground flex flex-col gap-1.5 bg-sidebar/50 rounded-r-lg"
        >
          {renderBlocks(quoteLines, `${bKey}-bq`)}
        </blockquote>,
      )
      continue
    }

    const listMarker = matchListMarker(line)
    if (listMarker) {
      const { items, nextIdx } = parseListBlock(lines, i, listMarker.ordered, listMarker.indent)
      i = nextIdx
      if (listMarker.ordered) {
        const startNum = items[0]?.number && items[0].number > 1 ? items[0].number : undefined
        blocks.push(
          <ol key={bKey} start={startNum} className="list-decimal pl-5 flex flex-col gap-2 text-foreground">
            {items.map((item, idx) => (
              <li key={`${bKey}-li-${idx}`} className="leading-relaxed pl-0.5">
                <div>{renderLinesWithBreaks(item.bodyLines, `${bKey}-li-${idx}`)}</div>
                {item.subListLines.length > 0 && (
                  <div className="mt-1.5 flex flex-col gap-1.5">
                    {renderBlocks(item.subListLines, `${bKey}-sub-${idx}`)}
                  </div>
                )}
              </li>
            ))}
          </ol>,
        )
      } else {
        blocks.push(
          <ul key={bKey} className="list-disc pl-5 flex flex-col gap-1.5 text-foreground">
            {items.map((item, idx) => (
              <li key={`${bKey}-li-${idx}`} className="leading-relaxed pl-0.5">
                <div>{renderLinesWithBreaks(item.bodyLines, `${bKey}-li-${idx}`)}</div>
                {item.subListLines.length > 0 && (
                  <div className="mt-1.5 flex flex-col gap-1.5">
                    {renderBlocks(item.subListLines, `${bKey}-sub-${idx}`)}
                  </div>
                )}
              </li>
            ))}
          </ul>,
        )
      }
      continue
    }

    const paraLines: string[] = [line.trimEnd()]
    i += 1
    while (i < lines.length && !isBlockStarter(lines, i)) {
      paraLines.push(lines[i].trimEnd())
      i += 1
    }
    blocks.push(
      <p key={bKey} className="leading-relaxed">
        {renderLinesWithBreaks(paraLines, bKey)}
      </p>,
    )
  }

  return blocks
}

export const MarkdownContent = memo(function MarkdownContent({
  content,
  className = '',
}: MarkdownContentProps) {
  const normalized = content.replace(/\r\n?/g, '\n')
  const lines = normalized.split('\n')

  return (
    <div
      data-testid="markdown-content"
      className={`flex flex-col gap-2.5 text-[13.5px] leading-relaxed text-foreground break-words ${className}`.trim()}
    >
      {renderBlocks(lines, 'md')}
    </div>
  )
})
