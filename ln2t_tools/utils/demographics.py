"""Utilities for creating MELD demographics files from BIDS participants.tsv."""

import logging
from pathlib import Path
from typing import List, Optional
import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)


def create_meld_demographics_from_participants(
    participants_tsv: Path,
    participant_labels: List[str],
    harmo_code: str,
    output_path: Path
) -> Optional[Path]:
    """Create MELD-compatible demographics CSV from BIDS participants.tsv.
    
    MELD requires demographics file with columns:
    - ID: Subject ID (e.g., sub-01)
    - Harmo code: Harmonization code (e.g., H1, H2)
    - Group: patient or control
    - Age at preoperative: Age (numeric)
    - Sex: male or female
    
    BIDS participants.tsv typically contains:
    - participant_id: Subject ID
    - age: Age (may need conversion)
    - sex: Sex (may be M/F or male/female)
    - group: Group (may be patient/control or other labels)
    
    Args:
        participants_tsv: Path to BIDS participants.tsv file
        participant_labels: List of participant IDs to include (without 'sub-' prefix)
        harmo_code: Harmonization code (e.g., 'H1', 'H2')
        output_path: Where to save the demographics CSV
        
    Returns:
        Path to created demographics file, or None if failed
    """
    if not participants_tsv.exists():
        logger.error(f"participants.tsv not found: {participants_tsv}")
        return None

    df = pd.read_csv(participants_tsv, sep='\t')
    if 'participant_id' not in df.columns:
        logger.error("participants.tsv must contain a 'participant_id' column")
        return None

    requested_ids = [f"sub-{label}" for label in participant_labels]
    df_filtered = df[df['participant_id'].isin(requested_ids)].copy()
    found_ids = set(df_filtered['participant_id'])
    missing_ids = set(requested_ids) - found_ids
    if missing_ids:
        logger.error(f"Participants missing from participants.tsv: {sorted(missing_ids)}")
        return None
    if df_filtered['participant_id'].duplicated().any():
        logger.error("participants.tsv contains duplicate participant_id rows for the selected cohort")
        return None

    demographics = pd.DataFrame()
    demographics['ID'] = df_filtered['participant_id']
    demographics['Harmo code'] = harmo_code

    if 'group' not in df_filtered.columns:
        logger.error("Column 'group' is required in participants.tsv for MELD harmonization.")
        return None
    demographics['Group'] = df_filtered['group'].astype("string").str.strip().str.lower()
    valid_groups = demographics['Group'].isin(['patient', 'control'])
    if not valid_groups.all():
        invalid = demographics.loc[~valid_groups, 'Group'].unique()
        logger.error(f"Invalid group values found: {invalid}. MELD expects 'patient' or 'control'.")
        return None

    age_col = next(
        (
            candidate
            for candidate in ('age', 'Age', 'age_at_preoperative', 'Age at preoperative')
            if candidate in df_filtered.columns
        ),
        None,
    )
    if age_col is None:
        logger.error(
            "Age column not found in participants.tsv. "
            f"Available columns: {df_filtered.columns.tolist()}"
        )
        return None
    demographics['Age at preoperative'] = pd.to_numeric(
        df_filtered[age_col], errors='coerce'
    )
    ages = demographics['Age at preoperative']
    if ages.isna().any() or not np.isfinite(ages).all() or (ages < 0).any():
        missing_age = demographics.loc[
            ages.isna() | ~np.isfinite(ages) | (ages < 0), 'ID'
        ].tolist()
        logger.error(f"Missing, invalid, or negative age values for: {missing_age}")
        return None
    if demographics['Age at preoperative'].nunique() < 2:
        logger.error(
            "Age has zero variance in the selected cohort; MELD ComBat "
            "harmonization requires demographic variability."
        )
        return None

    sex_col = next(
        (
            candidate
            for candidate in ('sex', 'Sex', 'gender', 'Gender')
            if candidate in df_filtered.columns
        ),
        None,
    )
    if sex_col is None:
        logger.error(
            "Sex column not found in participants.tsv. "
            f"Available columns: {df_filtered.columns.tolist()}"
        )
        return None
    normalized_sex = df_filtered[sex_col].astype("string").str.strip().str.lower()
    normalized_sex = normalized_sex.replace({"m": "male", "f": "female"})
    demographics['Sex'] = normalized_sex
    if not demographics['Sex'].isin(['male', 'female']).all():
        invalid = df_filtered.loc[
            ~demographics['Sex'].isin(['male', 'female']), ['participant_id', sex_col]
        ]
        logger.error(
            f"Invalid sex values found:\n{invalid}\nMELD expects 'male' or 'female' (or M/F)."
        )
        return None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    demographics.to_csv(output_path, index=False)
    logger.info(f"Created MELD demographics file: {output_path}")
    logger.info(f"Demographics file contains {len(demographics)} subjects")
    logger.info(f"Group distribution: {demographics['Group'].value_counts().to_dict()}")
    logger.info(f"Sex distribution: {demographics['Sex'].value_counts().to_dict()}")
    logger.info(
        f"Age range: {demographics['Age at preoperative'].min():.1f} - "
        f"{demographics['Age at preoperative'].max():.1f}"
    )
    return output_path


def validate_meld_demographics(demographics_path: Path) -> bool:
    """Validate that demographics file has required MELD columns.
    
    Args:
        demographics_path: Path to demographics CSV file
        
    Returns:
        True if valid, False otherwise
    """
    required_columns = ['ID', 'Harmo code', 'Group', 'Age at preoperative', 'Sex']
    
    try:
        df = pd.read_csv(demographics_path)
        
        # Check for required columns
        missing_cols = set(required_columns) - set(df.columns)
        if missing_cols:
            logger.error(f"Demographics file missing required columns: {missing_cols}")
            return False
        
        # Validate values
        if df['Group'].isna().any() or not df['Group'].isin(['patient', 'control']).all():
            logger.error("Group column must contain only 'patient' or 'control'")
            return False
        
        ages = pd.to_numeric(df['Age at preoperative'], errors='coerce')
        if ages.isna().any() or not np.isfinite(ages).all() or (ages < 0).any():
            logger.error("Age at preoperative must contain finite, non-negative numeric values")
            return False
        if ages.nunique() < 2:
            logger.error("Age at preoperative has zero variance")
            return False
        
        if df['Sex'].isna().any() or not df['Sex'].isin(['male', 'female']).all():
            logger.error("Sex column must contain only 'male' or 'female'")
            return False
        
        logger.info(f"Demographics file validated successfully: {len(df)} subjects")
        return True
        
    except Exception as e:
        logger.error(f"Error validating demographics file: {e}")
        return False
