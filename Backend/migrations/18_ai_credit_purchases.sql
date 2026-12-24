CREATE TABLE IF NOT EXISTS public.ai_credit_packages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    credits integer NOT NULL CHECK (credits > 0),
    amount integer NOT NULL CHECK (amount > 0),
    currency text NOT NULL DEFAULT 'INR' CHECK (currency = 'INR'),
    active boolean NOT NULL DEFAULT true
);

CREATE TABLE IF NOT EXISTS public.ai_credit_purchases (
    order_id uuid PRIMARY KEY REFERENCES public.orders(id),
    package_id uuid NOT NULL REFERENCES public.ai_credit_packages(id),
    package_name text NOT NULL,
    credits integer NOT NULL CHECK (credits > 0),
    captured_payment_id text UNIQUE,
    captured_at timestamptz,
    CHECK ((captured_payment_id IS NULL) = (captured_at IS NULL))
);

