import * as React from 'react'
import { cn } from '../../lib/utils'

export interface EmptyProps extends React.HTMLAttributes<HTMLDivElement> {
  icon?: React.ReactNode
  title: string
  description?: string
  action?: React.ReactNode
}

export const Empty: React.FC<EmptyProps> = ({
  className,
  icon,
  title,
  description,
  action,
  ...props
}) => (
  <div
    className={cn(
      'flex flex-col items-center justify-center gap-2 rounded-xl border border-border bg-card px-6 py-10 text-center',
      className,
    )}
    {...props}
  >
    {icon && (
      <div className="size-10 rounded-lg border border-border bg-secondary flex items-center justify-center text-muted-foreground mb-1">
        {icon}
      </div>
    )}
    <div className="text-[14px] font-medium text-foreground">{title}</div>
    {description && (
      <p className="max-w-sm text-[12.5px] text-muted-foreground leading-relaxed">{description}</p>
    )}
    {action && <div className="mt-2">{action}</div>}
  </div>
)
