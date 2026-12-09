import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Alert } from '../components/ui/alert'
import { Badge } from '../components/ui/badge'
import { Button } from '../components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card'
import { Kbd } from '../components/ui/kbd'
import { Switch } from '../components/ui/switch'

describe('Machined Graphite UI primitives integration', () => {
  it('renders Base-UI backed primitives without errors in jsdom', () => {
    render(
      <Card>
        <CardHeader>
          <CardTitle>Studio Core</CardTitle>
          <Badge variant="accent">Local</Badge>
        </CardHeader>
        <CardContent>
          <Alert variant="online">Gateway ready</Alert>
          <Button variant="default">Run Task</Button>
          <Switch aria-label="Toggle studio option" defaultChecked />
          <Kbd>Ctrl+K</Kbd>
        </CardContent>
      </Card>,
    )

    expect(screen.getByText('Studio Core')).toBeInTheDocument()
    expect(screen.getByText('Local')).toBeInTheDocument()
    expect(screen.getByText('Gateway ready')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Run Task' })).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Toggle studio option' })).toBeInTheDocument()
    expect(screen.getByText('Ctrl+K')).toBeInTheDocument()
  })
})
