import * as React from 'react'
import { cn } from '../../lib/utils'

export const Skeleton: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({ className, ...props }) => (
  <div
    className={cn('rounded-lg bg-secondary/70 border border-border', className)}
    aria-hidden="true"
    {...props}
  />
)
