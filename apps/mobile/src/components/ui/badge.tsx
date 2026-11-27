import * as React from 'react'
import { cn } from '../../lib/utils'

export type BadgeVariant = 'default' | 'secondary' | 'outline' | 'positive' | 'warning' | 'destructive'

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant
}

const VARIANT_CLASSES: Record<BadgeVariant, string> = {
  default: 'bg-primary text-primary-foreground border-transparent',
  secondary: 'bg-secondary text-secondary-foreground border-border',
  outline: 'bg-transparent text-muted-foreground border-border',
  positive: 'bg-[#4cc38a]/12 text-[#4cc38a] border-[#4cc38a]/25',
  warning: 'bg-[#f5a623]/12 text-[#f5a623] border-[#f5a623]/25',
  destructive: 'bg-[#e5484d]/12 text-[#f28b8f] border-[#e5484d]/25',
}

export const Badge = React.forwardRef<HTMLSpanElement, BadgeProps>(
  ({ className, variant = 'secondary', ...props }, ref) => (
    <span
      ref={ref}
      className={cn(
        'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11.5px] font-medium tabular-nums leading-4',
        VARIANT_CLASSES[variant],
        className,
      )}
      {...props}
    />
  ),
)
Badge.displayName = 'Badge'
