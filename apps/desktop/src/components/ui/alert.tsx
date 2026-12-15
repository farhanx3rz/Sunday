import * as React from 'react'
import { cva, type VariantProps } from 'class-variance-authority'
import { cn } from '../../lib/utils'

const alertVariants = cva(
  'flex items-start gap-3 rounded-lg border px-4 py-3 text-[13px] leading-relaxed',
  {
    variants: {
      variant: {
        default: 'border-border bg-card text-foreground',
        warning: 'border-accent/30 bg-accent/[0.06] text-foreground',
        accent: 'border-accent/30 bg-accent/[0.06] text-foreground',
        destructive: 'border-destructive/30 bg-destructive/[0.08] text-[#f28b8f]',
        positive: 'border-positive/30 bg-positive/[0.06] text-foreground',
        online: 'border-online/30 bg-online/[0.06] text-foreground',
      },
    },
    defaultVariants: {
      variant: 'default',
    },
  },
)

export type AlertVariant = NonNullable<VariantProps<typeof alertVariants>['variant']>

export interface AlertProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof alertVariants> {}

export const Alert = React.forwardRef<HTMLDivElement, AlertProps>(
  ({ className, variant, ...props }, ref) => (
    <div
      ref={ref}
      role="alert"
      className={cn(alertVariants({ variant }), className)}
      {...props}
    />
  ),
)
Alert.displayName = 'Alert'
