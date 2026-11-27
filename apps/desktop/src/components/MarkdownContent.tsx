import { Fragment, useState, type ReactNode } from 'react'
import { Check, Copy } from 'lucide-react'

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
  while (url.endsWith(')') && (url.match(/\(/g)?.length ?? 0) < (url.match(/\)/g)?.length ?? 0)) {
    trailing = ')' + trailing
    url = url.slice(0, -1)
  }
  return { url, trailing }
}

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = []
  // Match inline code, markdown links, bold+italic, bold, italic, strikethrough, or bare URLs
  const pattern =
    /`([^`\n]+)`|\[([^\]\n]+)\]\(([^)\s]+)\)|\*\*\*([^*\n]+)\*\*\*|\*\*([^*\n]+)\*\*|__([^_\n]+)__|~~([^~\n]+)~~|\*([^*\n]+)\*|(?<=^|[\s([{"'])_([^_\n]+?)_(?=$|[\s.,;:!?)}\]"'])|(https?:\/\/[^\s<>]+)/g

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
          className="font-mono text-[12px] px-1.5 py-0.5 rounded bg-white/[0.05] text-[#ececef] border border-white/[0.08]"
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
            className="text-amber-300 underline decoration-amber-300/40 hover:text-amber-200 hover:decoration-amber-200 transition-colors break-words"
          >
            {renderInline(linkText, `${key}-lbl`)}
          </a>,
        )
      } else {
        nodes.push(
          <span key={key} className="text-white/75">
            {linkText}
          </span>,
        )
      }
    } else if (match[4] !== undefined) {
      nodes.push(
        <strong key={key} className="font-semibold italic text-white">
          {renderInline(match[4], `${key}-bi`)}
        </strong>,
      )
    } else if (match[5] !== undefined || match[6] !== undefined) {
      nodes.push(
        <strong key={key} className="font-semibold text-white">
          {renderInline(match[5] ?? match[6], `${key}-b`)}
        </strong>,
      )
    } else if (match[7] !== undefined) {
      nodes.push(
        <del key={key} className="text-white/50 line-through">
          {renderInline(match[7], `${key}-del`)}
        </del>,
      )
    } else if (match[8] !== undefined || match[9] !== undefined) {
      nodes.push(
        <em key={key} className="italic text-white/95">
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
              className="text-amber-300 underline decoration-amber-300/40 hover:text-amber-200 transition-colors break-all"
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
  const [copied, setCopied] = useState(false)

  const handleCopy = async () => {
    try {
      await navigator.clipboard?.writeText(code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      // Clipboard unavailable in restricted test/browser context
    }
  }

  return (
    <div className="my-2.5 rounded-lg border border-border bg-background overflow-hidden">
      <div className="flex items-center justify-between px-3 py-1.5 bg-card border-b border-border text-[11.5px] text-muted-foreground">
        <span className="font-mono">{language || 'text'}</span>
        <button
          type="button"
          onClick={() => void handleCopy()}
          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded hover:bg-white/[0.08] text-white/60 hover:text-white transition"
          aria-label="Copy code block"
        >
          {copied ? <Check size={12} className="text-emerald-300" /> : <Copy size={12} />}
          <span>{copied ? 'Copied' : 'Copy'}</span>
        </button>
      </div>
      <pre className="p-3 overflow-x-auto text-[12px] leading-relaxed font-mono text-white/90">
        <code>{code}</code>
      </pre>
    </div>
  )
}

function isTableDividerLine(line: string): boolean {
  return /^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/.test(line)
}

function parseTableCells(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '')
  return trimmed.split('|').map((cell) => cell.trim())
}

function isHorizontalRule(line: string): boolean {
  return /^\s*(?:---+|\*\*\*+|___+)\s*$/.test(line)
}

function isHeading(line: string): RegExpMatchArray | null {
  return line.match(/^(#{1,4})\s+(.+)$/)
}

function isCodeFenceStart(line: string): RegExpMatchArray | null {
  return line.match(/^```([\w.+-]*)\s*$/)
}

function isBlockquoteLine(line: string): boolean {
  return /^\s*>\s?/.test(line)
}

function matchListMarker(line: string): { ordered: boolean; indent: number; number?: number; text: string } | null {
  const ord = line.match(/^(\s*)(\d+)\.\s+(.*)$/)
  if (ord) {
    return { ordered: true, indent: ord[1].length, number: Number(ord[2]), text: ord[3] }
  }
  const unord = line.match(/^(\s*)[-*•]\s+(.*)$/)
  if (unord) {
    return { ordered: false, indent: unord[1].length, text: unord[2] }
  }
  return null
}

function isBlockStarter(lines: string[], idx: number): boolean {
  const line = lines[idx]
  if (!line.trim()) return true
  if (isCodeFenceStart(line)) return true
  if (isHeading(line)) return true
  if (isHorizontalRule(line)) return true
  if (isBlockquoteLine(line)) return true
  if (matchListMarker(line)) return true
  if (idx + 1 < lines.length && line.includes('|') && isTableDividerLine(lines[idx + 1])) return true
  return false
}

interface ParsedListItem {
  number?: number
  bodyLines: string[]
  subListLines: string[]
}

function parseListBlock(
  lines: string[],
  startIdx: number,
  ordered: boolean,
  baseIndent: number,
): { items: ParsedListItem[]; nextIdx: number } {
  const items: ParsedListItem[] = []
  let i = startIdx

  while (i < lines.length) {
    const marker = matchListMarker(lines[i])
    if (!marker || marker.ordered !== ordered || marker.indent !== baseIndent) {
      break
    }

    const bodyLines: string[] = [marker.text]
    const subListLines: string[] = []
    i += 1

    while (i < lines.length) {
      const cur = lines[i]
      if (!cur.trim()) {
        // Peek ahead past blank lines to see if next line continues this item or starts next sibling
        let peek = i + 1
        while (peek < lines.length && !lines[peek].trim()) peek += 1
        if (peek >= lines.length) {
          i = peek
          break
        }
        const peekLine = lines[peek]
        const peekMarker = matchListMarker(peekLine)
        if (peekMarker && peekMarker.ordered === ordered && peekMarker.indent === baseIndent) {
          i = peek
          break
        }
        const peekIndent = peekLine.length - peekLine.trimStart().length
        if (peekIndent > baseIndent) {
          i = peek
          continue
        }
        i = peek
        break
      }

      const curMarker = matchListMarker(cur)
      if (curMarker) {
        if (curMarker.indent > baseIndent) {
          subListLines.push(cur)
          i += 1
          continue
        }
        break
      }

      const curIndent = cur.length - cur.trimStart().length
      if (curIndent > baseIndent && !isCodeFenceStart(cur)) {
        if (subListLines.length > 0) {
          subListLines.push(cur)
        } else {
          bodyLines.push(cur.trim())
        }
        i += 1
        continue
      }

      if (isCodeFenceStart(cur) || isHeading(cur) || isHorizontalRule(cur) || isBlockquoteLine(cur)) {
        break
      }

      if (curIndent === baseIndent && !isBlockStarter(lines, i)) {
        bodyLines.push(cur.trim())
        i += 1
        continue
      }

      break
    }

    items.push({ number: marker.number, bodyLines, subListLines })
  }

  return { items, nextIdx: i }
}

function renderLinesWithBreaks(lines: string[], keyPrefix: string): ReactNode[] {
  return lines.map((line, lineIdx) => (
    <Fragment key={`${keyPrefix}-ln-${lineIdx}`}>
      {lineIdx > 0 && <br />}
      {renderInline(line, `${keyPrefix}-in-${lineIdx}`)}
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

    const bKey = `${keyPrefix}-b-${blockIdx++}`

    // 1. Fenced code block (handles unclosed blocks gracefully during streaming)
    const fence = isCodeFenceStart(line)
    if (fence) {
      const lang = fence[1] || ''
      const codeLines: string[] = []
      i += 1
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
        codeLines.push(lines[i])
        i += 1
      }
      if (i < lines.length && /^\s*```\s*$/.test(lines[i])) {
        i += 1
      }
      blocks.push(<CodeBlock key={bKey} language={lang} code={codeLines.join('\n')} />)
      continue
    }

    // 2. Headings (# .. ####)
    const heading = isHeading(line)
    if (heading) {
      const level = heading[1].length
      const hContent = renderInline(heading[2].trim(), bKey)
      if (level === 1) {
        blocks.push(
          <h1 key={bKey} className="text-[16px] font-semibold text-white tracking-tight mt-3 first:mt-0">
            {hContent}
          </h1>,
        )
      } else if (level === 2) {
        blocks.push(
          <h2 key={bKey} className="text-[14.5px] font-semibold text-white tracking-tight mt-2.5 first:mt-0">
            {hContent}
          </h2>,
        )
      } else if (level === 3) {
        blocks.push(
          <h3 key={bKey} className="text-[13.5px] font-semibold text-white/95 mt-2 first:mt-0">
            {hContent}
          </h3>,
        )
      } else {
        blocks.push(
          <h4 key={bKey} className="text-[13px] font-semibold text-white/90 mt-1.5 first:mt-0">
            {hContent}
          </h4>,
        )
      }
      i += 1
      continue
    }

    // 3. Horizontal rule
    if (isHorizontalRule(line)) {
      blocks.push(<hr key={bKey} className="my-3 border-white/[0.1]" />)
      i += 1
      continue
    }

    // 4. GFM Table
    if (i + 1 < lines.length && line.includes('|') && isTableDividerLine(lines[i + 1])) {
      const headers = parseTableCells(line)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(parseTableCells(lines[i]))
        i += 1
      }
      blocks.push(
        <div key={bKey} className="my-2 overflow-x-auto rounded-lg border border-white/[0.07] bg-[#0b0b0e]">
          <table className="w-full text-left border-collapse text-[12.5px]">
            <thead>
              <tr className="border-b border-white/[0.1] bg-white/[0.04]">
                {headers.map((h, ci) => (
                  <th key={`${bKey}-th-${ci}`} className="px-3 py-2 font-semibold text-white/95">
                    {renderInline(h, `${bKey}-th-${ci}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.06]">
              {rows.map((row, ri) => (
                <tr key={`${bKey}-tr-${ri}`} className="hover:bg-white/[0.02]">
                  {headers.map((_, ci) => (
                    <td key={`${bKey}-td-${ri}-${ci}`} className="px-3 py-2 text-white/85 align-top">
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

    // 5. Blockquote
    if (isBlockquoteLine(line)) {
      const quoteLines: string[] = []
      while (i < lines.length && isBlockquoteLine(lines[i])) {
        quoteLines.push(lines[i].replace(/^\s*>\s?/, ''))
        i += 1
      }
      blocks.push(
        <blockquote
          key={bKey}
          className="my-2 border-l-2 border-amber-300/45 pl-3.5 py-0.5 text-white/80 space-y-1.5 bg-white/[0.015] rounded-r-lg"
        >
          {renderBlocks(quoteLines, `${bKey}-bq`)}
        </blockquote>,
      )
      continue
    }

    // 6. Ordered or Unordered list
    const listMarker = matchListMarker(line)
    if (listMarker) {
      const { items, nextIdx } = parseListBlock(lines, i, listMarker.ordered, listMarker.indent)
      i = nextIdx
      if (listMarker.ordered) {
        const startNum = items[0]?.number && items[0].number > 1 ? items[0].number : undefined
        blocks.push(
          <ol key={bKey} start={startNum} className="list-decimal pl-5 space-y-2 text-white/90">
            {items.map((item, idx) => (
              <li key={`${bKey}-li-${idx}`} className="leading-relaxed pl-0.5">
                <div>{renderLinesWithBreaks(item.bodyLines, `${bKey}-li-${idx}`)}</div>
                {item.subListLines.length > 0 && (
                  <div className="mt-1.5 space-y-1.5">{renderBlocks(item.subListLines, `${bKey}-sub-${idx}`)}</div>
                )}
              </li>
            ))}
          </ol>,
        )
      } else {
        blocks.push(
          <ul key={bKey} className="list-disc pl-5 space-y-1.5 text-white/90">
            {items.map((item, idx) => (
              <li key={`${bKey}-li-${idx}`} className="leading-relaxed pl-0.5">
                <div>{renderLinesWithBreaks(item.bodyLines, `${bKey}-li-${idx}`)}</div>
                {item.subListLines.length > 0 && (
                  <div className="mt-1.5 space-y-1.5">{renderBlocks(item.subListLines, `${bKey}-sub-${idx}`)}</div>
                )}
              </li>
            ))}
          </ul>,
        )
      }
      continue
    }

    // 7. Paragraph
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

export function MarkdownContent({ content, className = '' }: MarkdownContentProps) {
  const normalized = content.replace(/\r\n?/g, '\n')
  const lines = normalized.split('\n')

  return (
    <div
      data-testid="markdown-content"
      className={`space-y-2.5 text-[13.5px] leading-relaxed text-white/90 break-words ${className}`.trim()}
    >
      {renderBlocks(lines, 'md')}
    </div>
  )
}
