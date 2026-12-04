import '@testing-library/jest-dom/vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import App from './App'

describe('ASEP dashboard', () => {
  it('renders the engineering platform navigation', () => {
    render(<MemoryRouter><App /></MemoryRouter>)
    expect(screen.getByText('ASEP')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Overview' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Task Queue' })).toBeInTheDocument()
    expect(screen.getAllByRole('link', { name: 'New Task' }).length).toBeGreaterThan(0)
  })
})
