-- 0003: SAC certificate numbers are 'S' + 13 digits (e.g. S0980520110004); 0001 declared CHAR(13). Reported by T07.
ALTER TABLE analysts MODIFY sac_no CHAR(14) NULL;
