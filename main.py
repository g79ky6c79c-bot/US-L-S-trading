import numpy as np
import pandas as pd
import yfinance as yf
from flask import Flask, render_template, request, jsonify
import datetime
import os
import json

# --- CONFIGURATION ---
current_dir = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, template_folder=current_dir, static_folder=current_dir)
CACHE_DIR = os.path.join(current_dir, "market_data_cache")
PORTFOLIO_FILE = os.path.join(current_dir, "portfolio.json")

if not os.path.exists(CACHE_DIR): os.makedirs(CACHE_DIR)

# --- GESTIONNAIRE DE PORTEFEUILLE (LONG & SHORT) ---
class PortfolioManager:
    def __init__(self):
        self.load_portfolio()

    def load_portfolio(self):
        if os.path.exists(PORTFOLIO_FILE):
            try:
                with open(PORTFOLIO_FILE, 'r') as f:
                    self.data = json.load(f)
                # Vérif structure
                if self.data['holdings'] and isinstance(list(self.data['holdings'].values())[0], int):
                    self.reset_portfolio()
            except:
                self.reset_portfolio()
        else:
            self.reset_portfolio()

    def reset_portfolio(self):
        self.data = {
            "cash": 10000.0,
            "initial_capital": 10000.0,
            "holdings": {}, 
            "history": [],
            "logs": []
        }
        self.save_portfolio()

    def save_portfolio(self):
        with open(PORTFOLIO_FILE, 'w') as f:
            json.dump(self.data, f, indent=4)

    # --- CŒUR DU SYSTÈME D'ORDRES ---
    def execute_trade(self, ticker, signal_type, price, reason):
        # signal_type: "GO_LONG", "GO_SHORT", "CLOSE_LONG", "CLOSE_SHORT"
        
        qty_current = 0
        if ticker in self.data['holdings']:
            qty_current = self.data['holdings'][ticker]['qty']

        # 1. OUVERTURE DE POSITION
        if signal_type == "OPEN":
            # Si on a déjà une position, on ne fait rien (pour simplifier)
            if qty_current != 0: return False
            
            # Calcul taille position (20% du capital théorique)
            target_amount = self.data['initial_capital'] * 0.20
            qty_to_trade = int(target_amount / price)
            if qty_to_trade < 1: return False

            # LONG (Achat classique)
            if "BUY" in reason or "LONG" in reason:
                cost = qty_to_trade * price
                if self.data['cash'] >= cost:
                    self.data['cash'] -= cost
                    self.data['holdings'][ticker] = {'qty': qty_to_trade, 'entry': price, 'type': 'LONG'}
                    self.log(f"OPEN LONG {qty_to_trade} {ticker} @ ${price:.2f}", "LONG")
                    return True
            
            # SHORT (Vente à découvert)
            elif "SELL" in reason or "SHORT" in reason:
                # En short, on reçoit du cash (crédit) mais on a une dette en actions
                # On check juste si on a assez de cash pour couvrir une hausse de 20% (marge simple)
                collateral = qty_to_trade * price
                if self.data['cash'] >= (collateral * 0.5): 
                    self.data['cash'] += collateral # On reçoit le cash de la vente
                    self.data['holdings'][ticker] = {'qty': -qty_to_trade, 'entry': price, 'type': 'SHORT'}
                    self.log(f"OPEN SHORT {qty_to_trade} {ticker} @ ${price:.2f}", "SHORT")
                    return True

        # 2. FERMETURE DE POSITION
        elif signal_type == "CLOSE":
            if qty_current == 0: return False
            
            entry = self.data['holdings'][ticker]['entry']
            pnl = 0
            
            # CLOTURE LONG (On VEND)
            if qty_current > 0:
                revenue = qty_current * price
                self.data['cash'] += revenue
                pnl = revenue - (qty_current * entry)
                self.log(f"CLOSE LONG {ticker}. PnL: {pnl:+.2f}$", "SELL")

            # CLOTURE SHORT (On RACHÈTE / BUY TO COVER)
            elif qty_current < 0:
                cost_to_cover = abs(qty_current) * price
                self.data['cash'] -= cost_to_cover
                # Gain Short = (Prix Entrée - Prix Sortie) * Qty
                pnl = (entry - price) * abs(qty_current)
                self.log(f"COVER SHORT {ticker}. PnL: {pnl:+.2f}$", "COVER")

            del self.data['holdings'][ticker]
            return True
            
        return False

    def log(self, msg, type_):
        print(f" {msg}")
        self.data['logs'].insert(0, {"time": datetime.datetime.now().strftime('%H:%M:%S'), "msg": msg, "type": type_})
        self.save_portfolio()

    def update_valuation(self, current_prices):
        stock_value = 0
        long_value = 0
        short_debt = 0
        detailed_positions = []
        
        for ticker, data in self.data['holdings'].items():
            qty = data['qty']
            entry = data['entry']
            pos_type = data['type']
            curr_price = current_prices.get(ticker, entry)
            
            # Calcul Valeur & PnL
            if pos_type == 'LONG':
                market_val = qty * curr_price
                unrealized_pnl = (curr_price - entry) * qty
                stock_value += market_val
                long_value += market_val
            else: # SHORT
                # Pour un short, la "valeur" est négative (c'est ce qu'on doit racheter)
                market_val = abs(qty) * curr_price 
                stock_value -= market_val 
                short_debt += market_val # On cumule la dette short
                unrealized_pnl = (entry - curr_price) * abs(qty)

            pnl_pct = (unrealized_pnl / (entry * abs(qty))) * 100

            detailed_positions.append({
                'ticker': ticker, 
                'qty': qty, 
                'entry': entry, 
                'current': curr_price,
                'type': pos_type,
                'pnl_val': unrealized_pnl,
                'pnl_pct': pnl_pct
            })
        
        # Equity Réelle = Cash Actuel (qui inclut le produit des ventes short) - Dette Short
        real_equity = self.data['cash'] - short_debt + long_value 
        # Note: Si on avait juste fait self.data['cash'] + stock_value, ça marcherait aussi mathématiquement 
        # car stock_value est déjà négatif pour les shorts. Mais on recalcule pour être sûr.
        real_equity = self.data['cash'] + stock_value 
        
        # --- MISE A JOUR GRAPHIQUE ---
        timestamp = datetime.datetime.now().strftime('%H:%M:%S')
        should_update = True
        if self.data['history']:
            if abs(self.data['history'][-1]['value'] - real_equity) < 0.01: should_update = False
        
        if should_update or not self.data['history']:
            self.data['history'].append({"time": timestamp, "value": real_equity})
            if len(self.data['history']) > 100: self.data['history'].pop(0)
            
        self.save_portfolio()
        
        # ON RETOURNE LE DETAIL LONG / SHORT
        return {
            "total_value": real_equity,
            "stock_value": stock_value, # Net Exposure
            "long_val": long_value,     # Assets
            "short_val": short_debt,    # Liabilities
            "positions": detailed_positions
        }

# --- MOTEUR TRADING (STRATÉGIE LONG/SHORT) ---
class BotEngine:
    def get_live_data(self, tickers):
        my_stocks = list(portfolio.data['holdings'].keys())
        full_list = list(set(tickers + my_stocks))
        print(f"SCANNING {len(full_list)} ASSETS...")

        try:
            data = yf.download(
                full_list, period="2mo", interval="1d", group_by='ticker', 
                threads=False, progress=False, auto_adjust=True
            )
            if data.empty: return pd.DataFrame()

            df_close = pd.DataFrame()
            if len(full_list) == 1:
                col = data['Close'] if 'Close' in data.columns else data
                df_close[full_list[0]] = col
            else:
                for t in full_list:
                    try:
                        if isinstance(data.columns, pd.MultiIndex):
                            if t in data.columns.levels[0] and 'Close' in data[t].columns:
                                df_close[t] = data[t]['Close']
                        elif t in data.columns:
                            df_close[t] = data[t]
                    except: pass
            
            return df_close.ffill()
        except Exception as e:
            print(f"Error: {e}")
            return pd.DataFrame()

    def run_cycle(self, tickers):
        df = self.get_live_data(tickers)
        if df.empty: return None

        current_prices = df.iloc[-1].to_dict()
        scan_results = []
        
        print("LONG/SHORT STRATEGY ANALYSIS...")
        
        for t in df.columns:
            series = df[t].dropna()
            if len(series) < 26: continue
            
            price = series.iloc[-1]
            
            # Indicateurs
            # RSI
            delta = series.diff()
            gain = (delta.where(delta > 0, 0)).rolling(14).mean()
            loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
            rs = gain / loss
            rsi = 100 - (100 / (1 + rs))
            rsi_val = rsi.iloc[-1]
            
            # MACD
            exp1 = series.ewm(span=12, adjust=False).mean()
            exp2 = series.ewm(span=26, adjust=False).mean()
            macd = exp1 - exp2
            signal_line = macd.ewm(span=9, adjust=False).mean()
            macd_val = macd.iloc[-1]
            sig_val = signal_line.iloc[-1]
            
            # --- LOGIQUE ---
            is_owned = t in portfolio.data['holdings']
            if is_owned:
    # On utilise .get() qui renvoie 'LONG' par défaut si le type n'existe pas
                pos_type = portfolio.data['holdings'][t].get('type', 'LONG') 
            else:
                pos_type = None
            status = "WAIT"
            
            # 1. SI ON EST CASH (RIEN)
            if not is_owned:
                # Signal ACHAT (LONG): RSI Bas + MACD Bullish
                if rsi_val < 35 or (macd_val > sig_val and rsi_val < 50):
                    if portfolio.execute_trade(t, "OPEN", price, "LONG"):
                        status = "OPEN LONG"
                
                # Signal VENTE A DÉCOUVERT (SHORT): RSI Haut + MACD Bearish
                elif rsi_val > 65 or (macd_val < sig_val and rsi_val > 50):
                    if portfolio.execute_trade(t, "OPEN", price, "SHORT"):
                        status = "OPEN SHORT"

            # 2. SI ON EST LONG
            elif pos_type == 'LONG':
                # On ferme si le RSI explose ou MACD s'inverse
                if rsi_val > 70 or macd_val < sig_val:
                    if portfolio.execute_trade(t, "CLOSE", price, "CLOSE LONG"):
                        status = "CLOSED LONG"

            # 3. SI ON EST SHORT
            elif pos_type == 'SHORT':
                # On ferme (rachete) si le RSI est bas ou MACD repart à la hausse
                if rsi_val < 30 or macd_val > sig_val:
                    if portfolio.execute_trade(t, "CLOSE", price, "COVER SHORT"):
                        status = "COVERED SHORT"
            
            scan_results.append({
                "ticker": t, "price": round(price, 2), "rsi": round(rsi_val, 1), 
                "pos": pos_type if is_owned else "-", "status": status
            })

        # Remplacer la fin de run_cycle par ceci :
        valuation_data = portfolio.update_valuation(current_prices)
        
        return {
            "portfolio": portfolio.data,
            "total_value": round(valuation_data['total_value'], 2),
            "stock_value": round(valuation_data['stock_value'], 2),
            "long_val": round(valuation_data['long_val'], 2),   # NOUVEAU
            "short_val": round(valuation_data['short_val'], 2), # NOUVEAU
            "positions": valuation_data['positions'],
            "scan": scan_results
        }

# --- SERVER ---
portfolio = PortfolioManager()
bot = BotEngine()

@app.route('/')
def index(): return render_template('index.html')

@app.route('/api/run', methods=['POST'])
def run():
    req = request.json
    res = bot.run_cycle(req.get('tickers', []))
    if res is None: return jsonify(None)
    return jsonify(res)

@app.route('/api/close_position', methods=['POST'])
def close_pos():
    req = request.json
    # On appelle CLOSE, le PortfolioManager saura si c'est une Vente ou un Rachat
    if portfolio.execute_trade(req.get('ticker'), "CLOSE", req.get('price'), "Manual Force Close"):
        return jsonify({"status": "closed"})
    return jsonify({"status": "error"}), 400

@app.route('/api/reset', methods=['POST'])
def reset():
    portfolio.reset_portfolio()
    return jsonify({"status": "ok"})

if __name__ == '__main__':
    app.run(debug=True, port=5000)