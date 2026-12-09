-- Default and migrate exercise targets to Target 1RM (one_rm).
ALTER TABLE public.exercise_targets
  ALTER COLUMN target_metric SET DEFAULT 'one_rm';

UPDATE public.exercise_targets
SET target_metric = 'one_rm'
WHERE target_metric IS DISTINCT FROM 'one_rm';
