import * as React from 'react'
import { cn } from '../../lib/utils'

export const Kbd: React.FC<React.HTMLAttributes<HTMLElement>> = ({ className, ...props }) => (
  <kbd
    className={cn(
      'inline-flex items-center justify-center h-5 min-w-5 px-1.5 rounded border border-border bg-secondary font-mono text-[11px] leading-none text-muted-foreground',
      className,
    )}
    {...props}
  />
)
