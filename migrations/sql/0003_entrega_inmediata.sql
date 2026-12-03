-- v2.4: el pedido de vitrina con entrega inmediata pasa a Listo al liquidarse (BE-004)
ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS entregainmediata BOOLEAN NOT NULL DEFAULT FALSE;
