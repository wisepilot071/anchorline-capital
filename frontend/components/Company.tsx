"use client";
import { useState } from "react";

export function Mark({symbol}: {symbol:string}) {
  const [failed, fail] = useState("");
  const local = ["JPM","SPCB","INTU","CAN","YTRA","PRZO","EVAX"].includes(symbol);
  const src = local ? "/marks/"+symbol+".png" : "https://financialmodelingprep.com/image-stock/"+encodeURIComponent(symbol)+".png";
  return <span className="company-mark" data-symbol={symbol} aria-hidden="true">
    {failed===symbol || !/^[A-Z][A-Z0-9.-]{0,9}$/.test(symbol) ? symbol.slice(0,2) :
      <img src={src} width={36} height={36} loading="lazy" referrerPolicy="no-referrer" onError={()=>fail(symbol)} alt="" />}
  </span>;
}
export function Company({symbol}: {symbol:string}) {
  return <span className="company-name"><Mark symbol={symbol}/>{symbol}</span>;
}
