# Clinical training cases

Open a case directly in the running console; there is no case chooser. Type or dictate one command at a time and press **Enter**.

| Case | Local demo URL | Show a target | Move away |
| --- | --- | --- | --- |
| Kidneys and renal mass · `KiTS-00004` (default) | http://localhost:8080/ | `Show the renal mass` | `Show the right kidney` |
| Liver mass and vessels · `HCC_002` | http://localhost:8080/?case=liver | `Show the liver mass` | `Show the portal vein` |
| Chest CT: lungs and heart · `LCTSC-Train-S1-001` | http://localhost:8080/?case=chest | `Show the heart` | `Show the left lung` |
| Legacy synthetic phantom (development) | http://localhost:8080/?case=demo-001 | `Show target Alpha` | `Show target Beta` |

To demonstrate replay, show the first target in a row. Submit `Rotate right 30 degrees`, then `Add this view to the report with the note Keep this angle`. Use the **Move away** command, then select **Restore view** on the saved entry to return to its CT slice, marker and camera angle.

## What ScrubView changed

ScrubView derives CT volumes for the training display from the de-identified TCIA DICOM images. The color overlays and 3D surface meshes use the published annotations: kidney and liver DICOM segmentations (SEG), and chest structure-set contours (RTSTRUCT). The colors and navigation landmarks are display aids. These views are for practicing navigation and saving references, not for diagnosis or treatment planning. Use of the data does not imply endorsement by the authors or TCIA.

### Source manifest: original TCIA identifiers

Use these public case IDs and Series Instance UIDs to find the archive inputs. Keep them with any rebuild. In `web/public/cases/<case>/manifest.json`, `asset_revision`, `series_uid` and each slice’s `sop_instance_uid` identify the shipped derivative. A saved view uses those identifiers to restore the exact slice and view.

| Source case | Original CT series | Original annotation series |
| --- | --- | --- |
| `KiTS-00004` | `1.3.6.1.4.1.14519.5.2.1.6919.4624.132429867342434000016984460248` | SEG `1.2.276.0.7230010.3.1.3.0.74469.1588583230.487863` |
| `HCC_002` | `1.3.6.1.4.1.14519.5.2.1.1706.8374.291108858467809891631011685789` | SEG `1.2.276.0.7230010.3.1.3.8323329.737.1600928582.74386` |
| `LCTSC-Train-S1-001` | `1.3.6.1.4.1.14519.5.2.1.7014.4598.330486033168582850130357263530` | RTSTRUCT `1.3.6.1.4.1.14519.5.2.1.7014.4598.267594131248797648024467762948` |

### Rebuild a case

From the repository root, install the imaging dependencies in your virtual environment with `python -m pip install -r scripts/requirements-imaging.txt`. Run only the line for the case you need:

```sh
python -m scripts.import_clinical_seg --case kidney
python -m scripts.import_clinical_seg --case liver
python -m scripts.import_clinical_chest
python scripts/make_demo_case.py  # development phantom
```

The clinical importers cache the TCIA source DICOMs outside the repository (`--cache` to override) and write the derived assets under `web/public/cases/`.

## Dataset credits and licenses

These licenses apply to the TCIA DICOM releases used here. Cite the dataset and DOI when showing or sharing its images, overlays or meshes.

**Kidney — C4KC-KiTS, `KiTS-00004`, arterial CT.** Heller, N., Sathianathen, N., Kalapara, A., Walczak, E., Moore, K., Kaluzniak, H., Rosenberg, J., Blake, P., Rengel, Z., Oestreich, M., Dean, J., Tradewell, M., Shah, A., Tejpaul, R., Edgerton, Z., Peterson, M., Raza, S., Regmi, S., Papanikolopoulos, N., Weight, C. (2019). *Data from C4KC-KiTS* [Data set]. The Cancer Imaging Archive. https://doi.org/10.7937/TCIA.2019.IX49E8NX

Collection: https://www.cancerimagingarchive.net/collection/c4kc-kits/ · CC BY 3.0: https://creativecommons.org/licenses/by/3.0/

**Liver — HCC-TACE-Seg, `HCC_002`.** Moawad, A. W., Fuentes, D., Morshid, A., Khalaf, A. M., Elmohr, M. M., Abusaif, A., Hazle, J. D., Kaseb, A. O., Hassan, M., Mahvash, A., Szklaruk, J., Qayyom, A., & Elsayes, K. (2021). *Multimodality annotated HCC cases with and without advanced imaging segmentation* [Data set]. The Cancer Imaging Archive. https://doi.org/10.7937/TCIA.5FNA-0924

Collection: https://www.cancerimagingarchive.net/collection/hcc-tace-seg/ · CC BY 4.0: https://creativecommons.org/licenses/by/4.0/

**Chest — LCTSC, `LCTSC-Train-S1-001`.** Yang, J., Sharp, G., Veeraraghavan, H., Van Elmpt, W., Dekker, A., Lustberg, T., & Gooding, M. (2017). *Data from Lung CT Segmentation Challenge (LCTSC) (Version 3)* [Data set]. The Cancer Imaging Archive. https://doi.org/10.7937/K9/TCIA.2017.3R3FVZ08

Collection: https://www.cancerimagingarchive.net/collection/lctsc/ · CC BY 3.0: https://creativecommons.org/licenses/by/3.0/

## TCIA usage policy

- Do not attempt to identify or contact participants, combine these data with other records to identify them, or generate identifying likenesses.
- In presentations, disclosures and publications, credit the specific dataset and The Cancer Imaging Archive using the full citation and DOI above.
- When redistributing images or derivatives, pass on that citation, the collection and license URLs, a description of changes, and the TCIA usage-policy URL below. Include the matching original TCIA notice from `docs/data-licenses/`: `C4KC-KiTS.txt`, `HCC-TACE-Seg.txt` or `LCTSC.txt`.
- If you mirror TCIA data or provide direct access through a tool or website, require downstream users to credit the datasets and link to the policy too. See TCIA’s Data Analysis Center guidance: https://www.cancerimagingarchive.net/tcia-data-analysis-center/

Full TCIA policy: https://www.cancerimagingarchive.net/data-usage-policies-and-restrictions/
