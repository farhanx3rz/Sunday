import * as React from 'react'
import { cva, type VariantProps } from 'class-variance-authority'
import { cn } from '../../lib/utils'

export const badgeVariants = cva(
  'inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[12px] font-medium tabular-nums leading-4',
  {
    variants: {
      variant: {
        default: 'bg-primary text-primary-foreground border-transparent',
        secondary: 'bg-secondary text-secondary-foreground border-border',
        outline: 'bg-transparent text-muted-foreground border-border',
        positive: 'bg-positive/12 text-positive border-positive/25',
        accent: 'bg-accent/12 text-accent border-accent/25',
        warning: 'bg-accent/12 text-accent border-accent/25',
        online: 'bg-online/12 text-online border-online/25',
        destructive: 'bg-destructive/12 text-[#f28b8f] border-destructive/25',
      },
    },
    defaultVariants: {
      variant: 'secondary',
    },
  },
)

export type BadgeVariant = NonNullable<VariantProps<typeof badgeVariants>['variant']>

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export const Badge = React.forwardRef<HTMLSpanElement, BadgeProps>(
  ({ className, variant, ...props }, ref) => (
    <span ref={ref} className={cn(badgeVariants({ variant }), className)} {...props} />
  ),
)
Badge.displayName = 'Badge'
