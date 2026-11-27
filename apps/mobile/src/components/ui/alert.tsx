import * as React from 'react'
import { cn } from '../../lib/utils'

export type AlertVariant = 'default' | 'warning' | 'destructive'

export interface AlertProps extends React.HTMLAttributes<HTMLDivElement> {
  variant?: AlertVariant
}

const VARIANT_CLASSES: Record<AlertVariant, string> = {
  default: 'border-border bg-card text-foreground',
  warning: 'border-[#f5a623]/28 bg-[#f5a623]/[0.06] text-foreground',
  destructive: 'border-[#e5484d]/28 bg-[#e5484d]/[0.07] text-[#f5b8ba]',
}

export const Alert = React.forwardRef<HTMLDivElement, AlertProps>(
  ({ className, variant = 'default', ...props }, ref) => (
    <div
      ref={ref}
      role="alert"
      className={cn(
        'flex items-start gap-3 rounded-xl border px-3.5 py-3 text-[13px] leading-relaxed',
        VARIANT_CLASSES[variant],
        className,
      )}
      {...props}
    />
  ),
)
Alert.displayName = 'Alert'
