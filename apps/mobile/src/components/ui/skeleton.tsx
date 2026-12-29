import * as React from 'react'
import { cn } from '../../lib/utils'

export type SkeletonProps = React.HTMLAttributes<HTMLDivElement>

export const Skeleton: React.FC<SkeletonProps> = ({ className, ...props }) => (
  <div
    aria-hidden="true"
    className={cn(
      'animate-pulse motion-reduce:animate-none rounded-lg bg-secondary/80',
      className,
    )}
    {...props}
  />
)
