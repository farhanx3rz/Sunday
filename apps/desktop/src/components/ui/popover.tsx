import * as React from 'react'
import { Popover as BasePopover } from '@base-ui/react/popover'
import { cn } from '../../lib/utils'

export const Popover = BasePopover.Root
export const PopoverTrigger = BasePopover.Trigger
export const PopoverClose = BasePopover.Close

export const PopoverContent = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof BasePopover.Popup> & {
    align?: 'start' | 'center' | 'end'
    side?: 'top' | 'bottom' | 'left' | 'right'
    sideOffset?: number
  }
>(({ className, align = 'end', side, sideOffset = 8, ...props }, ref) => (
  <BasePopover.Portal>
    <BasePopover.Positioner align={align} side={side} sideOffset={sideOffset} className="z-50">
      <BasePopover.Popup
        ref={ref}
        className={cn(
          'w-80 rounded-xl border border-white/[0.12] bg-popover p-4 text-popover-foreground transition-[transform,opacity] duration-150 ease-sunday data-[starting-style]:opacity-0 data-[starting-style]:scale-[0.98] data-[ending-style]:opacity-0 data-[ending-style]:scale-[0.98] focus-visible:outline-none',
          className,
        )}
        {...props}
      />
    </BasePopover.Positioner>
  </BasePopover.Portal>
))
PopoverContent.displayName = 'PopoverContent'
