import os
import base64
import zipfile
import oracledb
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def get_wallet_dir():
    wallet_b64 = os.environ.get("WALLET_BASE64")
    if wallet_b64:
        tmp_dir = "/tmp/wallet"
        if not os.path.exists(os.path.join(tmp_dir, "tnsnames.ora")):
            os.makedirs(tmp_dir, exist_ok=True)
            zip_path = "/tmp/wallet.zip"
            with open(zip_path, "wb") as f:
                f.write(base64.b64decode(wallet_b64))
            with zipfile.ZipFile(zip_path, "r") as z:
                z.extractall(tmp_dir)
        return tmp_dir
    return os.path.join(BASE_DIR, "Wallet_HSMSAPP")

def get_connection():
    wallet_dir = get_wallet_dir()
    return oracledb.connect(
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        dsn=os.environ.get("DB_DSN", "hsmsapp_medium"),
        config_dir=wallet_dir,
        wallet_location=wallet_dir,
        wallet_password=os.environ["WALLET_PASSWORD"],
    )