import * as React from 'react'
import { Menu as BaseMenu } from '@base-ui/react/menu'
import { cn } from '../../lib/utils'

export const DropdownMenu = BaseMenu.Root
export const DropdownMenuTrigger = BaseMenu.Trigger
export const DropdownMenuGroup = BaseMenu.Group
export const DropdownMenuGroupLabel = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof BaseMenu.GroupLabel>
>(({ className, ...props }, ref) => (
  <BaseMenu.GroupLabel
    ref={ref}
    className={cn('px-2.5 py-1 text-[11.5px] font-medium text-muted-foreground', className)}
    {...props}
  />
))
DropdownMenuGroupLabel.displayName = 'DropdownMenuGroupLabel'

export const DropdownMenuContent = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof BaseMenu.Popup> & {
    align?: 'start' | 'center' | 'end'
    side?: 'top' | 'bottom' | 'left' | 'right'
    sideOffset?: number
  }
>(({ className, align = 'start', side = 'bottom', sideOffset = 6, ...props }, ref) => (
  <BaseMenu.Portal>
    <BaseMenu.Positioner align={align} side={side} sideOffset={sideOffset} className="z-50">
      <BaseMenu.Popup
        ref={ref}
        className={cn(
          'min-w-[12rem] rounded-xl border border-white/[0.12] bg-popover p-1.5 text-popover-foreground transition-[transform,opacity] duration-150 ease-sunday data-[starting-style]:opacity-0 data-[starting-style]:scale-[0.98] data-[ending-style]:opacity-0 data-[ending-style]:scale-[0.98] focus-visible:outline-none',
          className,
        )}
        {...props}
      />
    </BaseMenu.Positioner>
  </BaseMenu.Portal>
))
DropdownMenuContent.displayName = 'DropdownMenuContent'

export const DropdownMenuItem = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof BaseMenu.Item>
>(({ className, ...props }, ref) => (
  <BaseMenu.Item
    ref={ref}
    className={cn(
      'flex items-center gap-2 rounded-lg px-2.5 py-2 text-[13px] text-foreground cursor-pointer select-none outline-none transition-colors duration-100 hover:bg-secondary focus:bg-secondary data-[highlighted]:bg-secondary data-[disabled]:pointer-events-none data-[disabled]:opacity-45',
      className,
    )}
    {...props}
  />
))
DropdownMenuItem.displayName = 'DropdownMenuItem'

export const DropdownMenuSeparator = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof BaseMenu.Separator>
>(({ className, ...props }, ref) => (
  <BaseMenu.Separator
    ref={ref}
    className={cn('my-1 h-px bg-border', className)}
    {...props}
  />
))
DropdownMenuSeparator.displayName = 'DropdownMenuSeparator'
