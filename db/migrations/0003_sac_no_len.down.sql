UPDATE analysts SET sac_no = NULL WHERE CHAR_LENGTH(sac_no) > 13;
ALTER TABLE analysts MODIFY sac_no CHAR(13) NULL;
