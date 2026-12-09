import * as React from 'react'
import { ToggleGroup as BaseToggleGroup } from '@base-ui/react/toggle-group'
import { Toggle as BaseToggle } from '@base-ui/react/toggle'
import { cn } from '../../lib/utils'

export const ToggleGroup = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof BaseToggleGroup>
>(({ className, ...props }, ref) => (
  <BaseToggleGroup
    ref={ref}
    className={cn(
      'inline-flex items-center gap-1 rounded-lg border border-border bg-sidebar p-1',
      className,
    )}
    {...props}
  />
))
ToggleGroup.displayName = 'ToggleGroup'

export const ToggleGroupItem = React.forwardRef<
  HTMLButtonElement,
  React.ComponentPropsWithoutRef<typeof BaseToggle>
>(({ className, ...props }, ref) => (
  <BaseToggle
    ref={ref}
    className={cn(
      'inline-flex h-7 items-center justify-center gap-1.5 rounded-md px-3 text-[12.5px] font-medium text-muted-foreground transition-[background-color,color,border-color] duration-150 ease-sunday cursor-pointer hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring data-[pressed]:bg-secondary data-[pressed]:text-foreground data-[pressed]:border data-[pressed]:border-white/[0.12] disabled:pointer-events-none disabled:opacity-45',
      className,
    )}
    {...props}
  />
))
ToggleGroupItem.displayName = 'ToggleGroupItem'
