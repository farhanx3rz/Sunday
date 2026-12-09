import * as React from 'react'
import { cn } from '../../lib/utils'

export interface SundayMarkProps extends React.SVGAttributes<SVGSVGElement> {
  size?: number
  tone?: 'local' | 'online' | 'neutral'
}

export const SundayMark: React.FC<SundayMarkProps> = ({
  size = 20,
  tone = 'local',
  className,
  ...props
}) => {
  const dotColor =
    tone === 'online' ? '#38bdf8' : tone === 'local' ? '#f5a623' : '#a1a1a6'

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      className={cn('shrink-0', className)}
      {...props}
    >
      <rect width="24" height="24" rx="6" fill="#19191b" stroke="rgba(237,237,237,0.12)" />
      <path
        d="M16 7.5H10.25C8.73122 7.5 7.5 8.73122 7.5 10.25C7.5 11.7688 8.73122 13 10.25 13H13.75C15.2688 13 16.5 14.2312 16.5 15.75C16.5 17.2688 15.2688 18.5 13.75 18.5H8"
        stroke="#ededed"
        strokeWidth="1.9"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="16.25" cy="7.5" r="1.5" fill={dotColor} />
    </svg>
  )
}
